#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for peer-load-high.

The sweep entries measure the project server while a high-rate neighbor workload
runs on the same node. The adapter compares TTFT, TPOT and throughput with the
same node and sweep in the two previous runs. TTFT, TPOT and request latency use
a 20 percent tolerance; throughput uses 15 percent. A change beyond tolerance
from both previous runs is a warning. The sweep command and server image are
compared as well, and a difference is an info finding so the reader knows the
comparison may not be like for like.
"""

import json
import os
import re
import xml.etree.ElementTree as ET

SPECS = (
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
                values.setdefault(f"{name}_{stat}_s", section[stat])
    throughput = (data.get("successes") or {}).get("throughput") or {}
    for key in ("total_tokens_per_sec", "output_tokens_per_sec", "requests_per_sec"):
        if throughput.get(key) is not None:
            values.setdefault(key, throughput[key])
    return values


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


def _normalize(command):
    text = " ".join(str(item) for item in command or [])
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"uat-t\d+-q\d+-s\d+(?:-w\d+)?", "<service>", text)
    return " ".join(text.split())


def _config_note(current, prior, step, findings):
    for view in prior:
        match = next(
            (
                item
                for item in view["steps"]
                if item.get("step") == "sweep"
                and item.get("node") == step.get("node")
                and item.get("sweep") == step.get("sweep")
            ),
            None,
        )
        if match and _normalize(step.get("command")) != _normalize(
            match.get("command")
        ):
            findings.append(
                _finding(
                    "info",
                    "sweep command differs from the previous run; comparison may not "
                    "be like for like",
                    node=step.get("node", ""),
                    step=step.get("step", ""),
                    prior=view["id"],
                )
            )
        here_server = next(
            (
                s.get("image")
                for s in current["all_steps"]
                if s.get("step") == "vllm-server"
            ),
            "",
        )
        there_server = next(
            (
                s.get("image")
                for s in view["all_steps"]
                if s.get("step") == "vllm-server"
            ),
            "",
        )
        if here_server and there_server and here_server != there_server:
            findings.append(
                _finding(
                    "info",
                    f"server image changed from {there_server} to {here_server}",
                    prior=view["id"],
                )
            )


def analyze(ctx):
    findings = []
    metrics = []
    current = ctx["current"]
    prior = ctx["prior"]
    steps = [step for step in current["steps"] if step.get("step") == "sweep"]
    if not steps:
        findings.append(_finding("info", "peer-load-high did not run"))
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
        values = _lifecycle(step_dir)
        if not values:
            findings.append(
                _finding("warning", f"{label} has no sweep results", node=node)
            )
            continue
        _config_note(current, prior, step, findings)

        drifted = []
        comparable = 0
        for name, unit, tolerance in SPECS:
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
