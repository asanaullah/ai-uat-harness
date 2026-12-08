#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for fio-virt.

The VM's disk path is measured with the same sweep entries as fio, but through
KubeVirt. There is no absolute floor, because the backing storage class decides
the numbers. Each sweep entry is compared with the same entry in the two
previous runs, with a 20 percent change from both flagged as a warning.
"""

import json
import os
import re
import xml.etree.ElementTree as ET

TOLERANCE = 20.0
STEP = "fio-client"
ENTRY = re.compile(
    r"(?m)^([A-Za-z0-9_.\-]+) - /[^\n]*?:\d+ @ "
    r"\d{1,2}/\d{1,2}/\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\n  (.*)$"
)
SPECS = (
    ("throughput_mb_s", "MB/s"),
    ("iops", "IOPS"),
    ("latency_p50_ms", "ms"),
    ("latency_p99_ms", "ms"),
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


def _metrics(step_dir):
    data = {}
    if step_dir:
        try:
            with open(os.path.join(step_dir, "fio.json")) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
    jobs = data.get("client_stats") or data.get("jobs") or []
    if jobs:
        job = jobs[0]
        io = job.get("read") or {}
        if not io.get("io_bytes"):
            io = job.get("write") or {}
        percentile = ((io.get("clat_ns") or {}).get("percentile")) or {}
        metrics = {
            "throughput_mb_s": (io.get("bw_bytes") or 0) / 1e6,
            "iops": io.get("iops"),
        }
        if "50.000000" in percentile:
            metrics["latency_p50_ms"] = float(percentile["50.000000"]) / 1e6
        if "99.000000" in percentile:
            metrics["latency_p99_ms"] = float(percentile["99.000000"]) / 1e6
        return metrics
    values = _entries(step_dir)
    return {name: values[name] for name, _ in SPECS if name in values}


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


def _config_note(current, prior, step, findings):
    for view in prior:
        match = next(
            (
                item
                for item in view["steps"]
                if item.get("step") == step.get("step")
                and item.get("node") == step.get("node")
                and item.get("sweep") == step.get("sweep")
            ),
            None,
        )
        if not match:
            continue
        here = _entries((current["results"] or {}).get(step.get("dir")))
        there = _entries((view["results"] or {}).get(match.get("dir")))
        for name in ("rw", "block_size", "jobs"):
            if (
                here.get(name) is not None
                and there.get(name) is not None
                and here[name] != there[name]
            ):
                findings.append(
                    _finding(
                        "info",
                        f"{name} changed from {there[name]} to {here[name]}; "
                        "comparison may not be like for like",
                        node=step.get("node", ""),
                        step=step.get("step", ""),
                        prior=view["id"],
                    )
                )


def analyze(ctx):
    findings = []
    metrics = []
    current = ctx["current"]
    prior = ctx["prior"]
    steps = [
        step
        for step in current["steps"]
        if step.get("step") == STEP and step.get("sweep")
    ]
    if not steps:
        findings.append(_finding("info", "fio-virt did not run"))
        return {"findings": findings, "metrics": metrics}

    for step in steps:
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
        if not step_dir:
            findings.append(_finding("warning", f"{label} has no results", node=node))
            continue
        values = _metrics(step_dir)
        if not values:
            findings.append(
                _finding("warning", f"{label} has no fio results", node=node)
            )
            continue
        _config_note(current, prior, step, findings)

        drifted = []
        comparable = 0
        for name, unit in SPECS:
            value = values.get(name)
            if value is None:
                continue
            prior_values = []
            for view in prior:
                match = next(
                    (
                        item
                        for item in view["steps"]
                        if item.get("step") == step.get("step")
                        and item.get("node") == node
                        and item.get("sweep") == sweep
                    ),
                    None,
                )
                other = (view["results"] or {}).get(match.get("dir")) if match else None
                prior_values.append(_metrics(other).get(name) if other else None)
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
                    delta is not None and abs(delta) > TOLERANCE for delta in deltas
                ):
                    drifted.append(
                        f"{name} {float(value):.2f} {unit} ({_changes(deltas)})"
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
                    f"{label}: {len(values)} metrics within {TOLERANCE:.0f}% of the last two runs",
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
