#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for iperf3.

There is no absolute bandwidth expectation, because the inter-node link varies
between clusters and even between runs. The adapter compares each directed pair
and stream count with the same measurement in the two previous runs. A change
of more than TOLERANCE percent from both is a warning.
"""

import os
import re
import xml.etree.ElementTree as ET

TOLERANCE = 20.0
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
    modes = {
        record.get("mode") for record in current["test_records"] if record.get("mode")
    }
    for view in prior:
        prior_modes = {
            record.get("mode") for record in view["test_records"] if record.get("mode")
        }
        missing = modes - prior_modes
        if missing:
            findings.append(
                _finding(
                    "info",
                    f"this run used mode {sorted(missing)}, which the previous run did not",
                    prior=view["id"],
                )
            )


def analyze(ctx):
    findings = []
    metrics = []
    current = ctx["current"]
    prior = ctx["prior"]
    _config_note(current, prior, findings)
    steps = [step for step in current["steps"] if step.get("step") == "iperf-client"]
    if not steps:
        findings.append(_finding("info", "iperf3 did not run"))
        return {"findings": findings, "metrics": metrics}

    for step in steps:
        pair = step.get("sequence_label", "")
        sweep = step.get("sweep", "")
        label = f"{pair} {sweep}".strip()
        if step.get("status") in ("failed", "timeout", "error"):
            findings.append(
                _finding(
                    "failure",
                    f"{label} failed: {step.get('reason') or step.get('status')}",
                    node=step.get("node", ""),
                    step=step.get("step", ""),
                )
            )
        step_dir = (current["results"] or {}).get(step.get("dir"))
        if not step_dir:
            findings.append(
                _finding(
                    "warning", f"{label} has no results", node=step.get("node", "")
                )
            )
            continue
        values = _entries(step_dir)
        value = values.get("bandwidth_gbps")
        if value is None:
            findings.append(
                _finding(
                    "warning",
                    f"{label} has no bandwidth measurement",
                    node=step.get("node", ""),
                )
            )
            continue
        value = float(value)

        prior_values = []
        for view in prior:
            match = next(
                (
                    item
                    for item in view["steps"]
                    if item.get("step") == "iperf-client"
                    and item.get("sequence_label", "") == pair
                    and item.get("sweep", "") == sweep
                ),
                None,
            )
            other = (view["results"] or {}).get(match.get("dir")) if match else None
            prior_values.append(
                _entries(other).get("bandwidth_gbps") if other else None
            )

        metrics.append(
            _metric(
                "bandwidth_gbps",
                value,
                "Gbps",
                node=step.get("node", ""),
                pair=pair,
                sweep=sweep,
                prior=[item for item in prior_values if item is not None],
            )
        )
        if len(prior_values) >= 2 and all(item is not None for item in prior_values):
            deltas = [_change(value, item) for item in prior_values]
            if all(delta is not None and abs(delta) > TOLERANCE for delta in deltas):
                findings.append(
                    _finding(
                        "warning",
                        f"{label}: {value:.2f} Gbps, changed {_changes(deltas)} "
                        f"from the last two runs ({prior_values[0]:.2f} and "
                        f"{prior_values[1]:.2f} Gbps)",
                        node=step.get("node", ""),
                        step=step.get("step", ""),
                    )
                )
            else:
                findings.append(
                    _finding(
                        "pass",
                        f"{label}: {value:.2f} Gbps, within {TOLERANCE:.0f}% of the "
                        f"last two runs ({prior_values[0]:.2f} and "
                        f"{prior_values[1]:.2f} Gbps)",
                        node=step.get("node", ""),
                        step=step.get("step", ""),
                    )
                )
        else:
            findings.append(
                _finding(
                    "info",
                    f"{label}: {value:.2f} Gbps; not enough comparable history",
                    node=step.get("node", ""),
                    step=step.get("step", ""),
                )
            )
    return {"findings": findings, "metrics": metrics, "uses_history": True}
