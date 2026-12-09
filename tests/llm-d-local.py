#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for llm-d-local.

Two things are measured. The pd-server log reports the KV cache transfer
throughput over cuda_ipc and NVLink; that is the achieved NVLink number. The
sweep step reports TTFT, TPOT and throughput for the colocated prefill/decode
setup. The NVLink number is held to 66 percent of the node's configured
nvlinkP2pBandwidth, and a change of more than 10 percent from both previous runs
is a warning. The sweep metrics use the same 15 to 20 percent tolerances as the
other inference tests.
"""

import glob
import json
import os
import re
import statistics
import xml.etree.ElementTree as ET

NV_TOLERANCE = 10.0
NV_FLOOR_PCT = 66.0
SWEEP_SPECS = (
    ("ttft_mean_s", "s", 20.0),
    ("tpot_mean_s", "s", 20.0),
    ("throughput_total_tokens_per_sec", "tok/s", 15.0),
    ("throughput_output_tokens_per_sec", "tok/s", 15.0),
    ("request_latency_mean_s", "s", 20.0),
)
ENTRY = re.compile(
    r"(?m)^([A-Za-z0-9_.\-]+) - /[^\n]*?:\d+ @ "
    r"\d{1,2}/\d{1,2}/\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\n  (.*)$"
)
KV = re.compile(
    r"KV Transfer metrics:.*?Avg xfer time \(ms\)=(?P<xfer>[\d.]+),.*?"
    r"P90 xfer time \(ms\)=(?P<p90>[\d.]+),.*?"
    r"Avg MB per transfer=(?P<mb>[\d.]+), "
    r"Throughput \(MB/s\)=(?P<mbps>[\d.]+)"
)


def _entries(step_dir):
    path = os.path.join(step_dir or "", "junit.xml")
    if not step_dir or not os.path.isfile(path):
        return {}
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return {}
    values = {}
    for case in root.iter("testcase"):
        text = (case.findtext("system-err") or "") + "\n"
        text += case.findtext("system-out") or ""
        for match in ENTRY.finditer(text):
            raw = match.group(2).strip()
            try:
                values[match.group(1)] = float(raw)
            except ValueError:
                values[match.group(1)] = raw
    return values


def _lifecycle(step_dir):
    values = _entries(step_dir)
    try:
        with open(os.path.join(step_dir, "summary_lifecycle_metrics.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return values
    latency = ((data.get("successes") or {}).get("latency")) or {}
    for key, name in (
        ("time_to_first_token", "ttft"),
        ("time_per_output_token", "tpot"),
        ("request_latency", "request_latency"),
    ):
        section = latency.get(key) or {}
        for stat in ("mean", "median", "p90", "p99"):
            if section.get(stat) is not None:
                values.setdefault(
                    f"{name}_{'mean' if stat == 'mean' else stat}_s", section[stat]
                )
    throughput = (data.get("successes") or {}).get("throughput") or {}
    for key in ("total_tokens_per_sec", "output_tokens_per_sec", "requests_per_sec"):
        if throughput.get(key) is not None:
            values.setdefault(key, throughput[key])
    return values


def _kv_log_path(view, step):
    log_dir = (view.get("logs") or {}).get(step.get("dir"))
    if not log_dir:
        return None
    path = os.path.join(log_dir, "pd-server.log")
    if os.path.isfile(path):
        return path
    found = sorted(glob.glob(os.path.join(log_dir, "*.log")))
    return found[0] if found else None


def _kv_metrics(path):
    if not path or not os.path.isfile(path):
        return []
    rows = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            match = KV.search(line)
            if match:
                rows.append(
                    {
                        "mb": float(match.group("mb")),
                        "mbps": float(match.group("mbps")),
                        "xfer_ms": float(match.group("xfer")),
                        "p90_ms": float(match.group("p90")),
                    }
                )
    big = [row for row in rows if row["mb"] >= 1000]
    return big or rows


def _summary(rows):
    if not rows:
        return None
    return {
        "mbps": statistics.median(row["mbps"] for row in rows),
        "xfer_ms": statistics.median(row["xfer_ms"] for row in rows),
        "p90_ms": statistics.median(row["p90_ms"] for row in rows),
        "mb": statistics.median(row["mb"] for row in rows),
        "count": len(rows),
    }


def _finding(severity, message, **fields):
    item = {"severity": severity, "message": message}
    item.update(
        {key: value for key, value in fields.items() if value not in (None, "")}
    )
    return item


def _metric(name, value, unit, **fields):
    item = {"name": name, "value": value, "unit": unit}
    item.update(
        {key: value for key, value in fields.items() if value not in (None, "")}
    )
    return item


def _change(current, prior):
    if current is None or not prior:
        return None
    return (current - prior) / abs(prior) * 100.0


def _changes(deltas):
    return ", ".join("n/a" if item is None else f"{item:+.1f}%" for item in deltas)


def _config_note(current, prior, findings):
    here = _entries(
        (current["results"] or {}).get(
            next(
                (
                    s.get("dir")
                    for s in current["steps"]
                    if s.get("step") == "pass-fail"
                ),
                "",
            )
        )
    )
    for view in prior:
        there = _entries(
            (view["results"] or {}).get(
                next(
                    (
                        s.get("dir")
                        for s in view["steps"]
                        if s.get("step") == "pass-fail"
                    ),
                    "",
                )
            )
        )
        parts = []
        for name in ("prefill_tp", "decode_tp"):
            if (
                here.get(name) is not None
                and there.get(name) is not None
                and here[name] != there[name]
            ):
                parts.append(f"{name} {there[name]} to {here[name]}")
        if parts:
            findings.append(
                _finding(
                    "info",
                    "GPU split changed: " + ", ".join(parts),
                    prior=view["id"],
                )
            )


def analyze(ctx):
    findings = []
    metrics = []
    current = ctx["current"]
    prior = ctx["prior"]
    if not current["steps"]:
        findings.append(_finding("info", "llm-d-local did not run"))
        return {"findings": findings, "metrics": metrics}
    _config_note(current, prior, findings)

    for step in current["steps"]:
        if step.get("step") != "pd-server":
            continue
        node = step.get("node") or step.get("sequence_label", "")
        if step.get("status") in ("failed", "timeout", "error"):
            findings.append(
                _finding(
                    "failure",
                    f"pd-server failed: {step.get('reason') or step.get('status')}",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        rows = _kv_metrics(_kv_log_path(current, step))
        summary = _summary(rows)
        if not summary:
            findings.append(
                _finding(
                    "warning", "no KV Transfer metrics in the pd-server log", node=node
                )
            )
            continue
        achieved = summary["mbps"] / 1000.0
        possible = ((current["cluster"].get(node) or {}).get("sanity") or {}).get(
            "nvlinkP2pBandwidth"
        )
        floor = NV_FLOOR_PCT / 100.0 * possible if possible else 100.0
        metrics.extend(
            [
                _metric("kv_transfer_gb_s", achieved, "GB/s", node=node),
                _metric("kv_transfer_xfer_ms", summary["xfer_ms"], "ms", node=node),
                _metric("kv_transfer_p90_ms", summary["p90_ms"], "ms", node=node),
                _metric("kv_transfer_mb_per_transfer", summary["mb"], "MB", node=node),
            ]
        )
        if possible:
            metrics.append(
                _metric(
                    "nvlink_ratio_pct",
                    achieved / possible * 100.0,
                    "%",
                    node=node,
                    possible_gb_s=possible,
                )
            )

        prior_values = []
        for view in prior:
            match = next(
                (
                    item
                    for item in view["steps"]
                    if item.get("step") == "pd-server" and item.get("node") == node
                ),
                None,
            )
            other = _summary(_kv_metrics(_kv_log_path(view, match))) if match else None
            prior_values.append(other["mbps"] / 1000.0 if other else None)

        if achieved < floor:
            ceiling = f" of the {possible:g} GB/s ceiling" if possible else ""
            findings.append(
                _finding(
                    "failure",
                    f"KV transfer median {achieved:.1f} GB/s, below {NV_FLOOR_PCT:.0f}%"
                    f"{ceiling}",
                    node=node,
                    metric="kv_transfer_gb_s",
                )
            )
        elif len(prior_values) >= 2 and all(item is not None for item in prior_values):
            deltas = [_change(achieved, item) for item in prior_values]
            if all(delta is not None and abs(delta) > NV_TOLERANCE for delta in deltas):
                findings.append(
                    _finding(
                        "warning",
                        f"KV transfer median {achieved:.1f} GB/s, changed {_changes(deltas)} "
                        f"from the last two runs ({prior_values[0]:.1f} and "
                        f"{prior_values[1]:.1f} GB/s)",
                        node=node,
                        metric="kv_transfer_gb_s",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "pass",
                        f"KV transfer median {achieved:.1f} GB/s, within "
                        f"{NV_TOLERANCE:.0f}% of the last two runs",
                        node=node,
                        metric="kv_transfer_gb_s",
                    )
                )
        else:
            findings.append(
                _finding(
                    "info",
                    f"KV transfer median {achieved:.1f} GB/s; not enough comparable history",
                    node=node,
                    metric="kv_transfer_gb_s",
                )
            )

    for step in current["steps"]:
        if step.get("step") != "sweep":
            continue
        node = step.get("node") or step.get("sequence_label", "")
        sweep = step.get("sweep", "")
        label = f"{node} {sweep}".strip()
        if step.get("status") in ("failed", "timeout", "error"):
            findings.append(
                _finding(
                    "failure",
                    f"{label} failed: {step.get('reason') or step.get('status')}",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        step_dir = (current["results"] or {}).get(step.get("dir"))
        values = _lifecycle(step_dir)
        if not values:
            findings.append(
                _finding("warning", f"{label} has no sweep results", node=node)
            )
            continue
        drifted = []
        comparable = 0
        for name, unit, tolerance in SWEEP_SPECS:
            value = values.get(name)
            if value is None:
                continue
            prior_values = []
            for view in prior:
                match = next(
                    (
                        item
                        for item in view["steps"]
                        if item.get("step") == "sweep"
                        and item.get("node") == node
                        and item.get("sweep") == sweep
                    ),
                    None,
                )
                other = (view["results"] or {}).get(match.get("dir")) if match else None
                prior_values.append(_lifecycle(other).get(name) if other else None)
            metrics.append(
                _metric(
                    name,
                    float(value),
                    unit,
                    node=node,
                    sweep=sweep,
                    prior=[item for item in prior_values if item is not None],
                )
            )
            if len(prior_values) >= 2 and all(
                item is not None for item in prior_values
            ):
                deltas = [_change(value, item) for item in prior_values]
                comparable += 1
                if all(
                    delta is not None and abs(delta) > tolerance for delta in deltas
                ):
                    drifted.append(
                        f"{name} {float(value):.3f} {unit} ({_changes(deltas)})"
                    )
        if drifted:
            findings.append(
                _finding(
                    "warning",
                    f"{label}: "
                    + ", ".join(drifted)
                    + " changed from both previous runs",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        elif comparable:
            findings.append(
                _finding(
                    "pass",
                    f"{label}: sweep metrics within tolerance of the last two runs",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        else:
            findings.append(
                _finding(
                    "info",
                    f"{label}: not enough comparable history",
                    node=node,
                    step=step.get("step", ""),
                )
            )
    return {"findings": findings, "metrics": metrics, "uses_history": True}
