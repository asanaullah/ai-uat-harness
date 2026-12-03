#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for iperf3-virt.

The useful absolute check is the cost of the virtualization path: compare the
pod-to-VM bandwidth with the same-node pod-to-pod iperf3 result in the same run.
Under 80 percent of that baseline is a warning even when earlier runs were also
low, because the gap is a property of the platform, not of the run. Drift across
the two previous runs uses the same 20 percent tolerance as iperf3.
"""

import os
import re
import xml.etree.ElementTree as ET

TOLERANCE = 20.0
BASELINE_PCT = 80.0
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


def _baseline(current, node, streams):
    """The same-node pod-to-pod iperf3 bandwidth for a stream count, if this run has it."""
    for step in current["all_steps"]:
        nodes = step.get("nodes") or []
        if (
            step.get("test") == "iperf3"
            and step.get("step") == "iperf-client"
            and len(nodes) == 1
            and nodes[0] == node
            and step.get("sweep") == f"streams-{streams}"
            and step.get("status") == "passed"
        ):
            step_dir = (current["results"] or {}).get(step.get("dir"))
            value = _entries(step_dir).get("bandwidth_gbps") if step_dir else None
            return float(value) if value is not None else None
    return None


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
        findings.append(_finding("info", "iperf3-virt did not run"))
        return {"findings": findings, "metrics": metrics}

    baseline_missing = False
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
        values = _entries(step_dir)
        value = values.get("bandwidth_gbps")
        if value is None:
            findings.append(
                _finding("warning", f"{label} has no bandwidth measurement", node=node)
            )
            continue
        value = float(value)
        direction = str(values.get("direction") or "")
        streams = int(
            values.get("streams") or (sweep.split("-")[-1] if "-" in sweep else 0)
        )

        if direction == "pod-to-vm":
            baseline = _baseline(current, node, streams)
            if baseline:
                ratio = value / baseline * 100.0
                if ratio < BASELINE_PCT:
                    findings.append(
                        _finding(
                            "warning",
                            f"{label}: virt bandwidth is {ratio:.0f}% of the same-node "
                            f"pod baseline ({value:.2f} against {baseline:.2f} Gbps)",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
                else:
                    findings.append(
                        _finding(
                            "pass",
                            f"{label}: virt bandwidth is {ratio:.0f}% of the same-node "
                            f"pod baseline ({value:.2f} against {baseline:.2f} Gbps)",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
                metrics.append(
                    _metric(
                        "virt_to_pod_pct",
                        ratio,
                        "%",
                        node=node,
                        sweep=sweep,
                        baseline_gbps=baseline,
                    )
                )
            else:
                baseline_missing = True

        prior_values = []
        for view in prior:
            match = next(
                (
                    item
                    for item in view["steps"]
                    if item.get("step") == "iperf-client"
                    and item.get("node") == node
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
                node=node,
                sweep=sweep,
                direction=direction,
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
                        node=node,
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
                        node=node,
                        step=step.get("step", ""),
                    )
                )
        else:
            findings.append(
                _finding(
                    "info",
                    f"{label}: {value:.2f} Gbps; not enough comparable history",
                    node=node,
                    step=step.get("step", ""),
                )
            )

    if baseline_missing:
        findings.append(
            _finding(
                "info",
                "no same-node iperf3 node-mode result in this run; the virt/pod ratio was not checked",
            )
        )
    return {"findings": findings, "metrics": metrics, "uses_history": True}
