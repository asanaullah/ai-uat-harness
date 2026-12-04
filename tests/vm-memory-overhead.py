#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for vm-memory-overhead.

The checkers boot a guest at three sizes and record the memory the launcher
reserves against the guest's memory. A failed check is a failure. The overhead
ratio is compared with the same guest size in the two previous runs; a change
of more than 10 percent from both is a warning.
"""

import os
import re
import xml.etree.ElementTree as ET

PASS = "guest memory overhead checks passed"
TOLERANCE = 10.0
ENTRY = re.compile(
    r"(?m)^([A-Za-z0-9_.\-]+) - /[^\n]*?:\d+ @ "
    r"\d{1,2}/\d{1,2}/\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\n  (.*)$"
)


def _cases(step_dir):
    path = os.path.join(step_dir or "", "junit.xml")
    if not step_dir or not os.path.isfile(path):
        return [], ""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return [], ""
    cases = []
    text = ""
    for case in root.iter("testcase"):
        text += (case.findtext("system-err") or "") + "\n"
        text += case.findtext("system-out") or ""
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")
        if failure is not None or error is not None:
            state = "failed"
        elif skipped is not None:
            state = "skipped"
        else:
            state = "passed"
        node = (
            failure if failure is not None else error if error is not None else skipped
        )
        message = ""
        if node is not None:
            message = node.get("message") or ""
            if not message:
                message = " ".join((node.text or "").split()).split("[FAILED]")[0]
            message = " ".join(message.split())
        cases.append((case.get("name", ""), state, message))
    return cases, text


def _entries(text):
    values = {}
    for match in ENTRY.finditer(text or ""):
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
    if current is None or prior in (None, 0):
        return None
    return (float(current) - float(prior)) / abs(float(prior)) * 100.0


def _changes(deltas):
    return ", ".join("n/a" if item is None else f"{item:+.1f}%" for item in deltas)


def _prior_values(prior, name):
    values = []
    for view in prior:
        found = None
        for step in view["steps"]:
            _, text = _cases((view["results"] or {}).get(step.get("dir")))
            entries = _entries(text)
            if name in entries:
                found = entries[name]
                break
        values.append(found)
    return values


def analyze(ctx):
    findings = []
    metrics = []
    for step in ctx["current"]["steps"]:
        cases, text = _cases((ctx["current"]["results"] or {}).get(step.get("dir")))
        if not cases:
            continue
        node = step.get("node") or step.get("sequence_label", "")
        failed = False
        for name, state, message in cases:
            if state == "failed":
                failed = True
                findings.append(
                    _finding(
                        "failure",
                        message or name,
                        node=node,
                        step=step.get("step", ""),
                    )
                )
        if not failed:
            findings.append(
                _finding("pass", PASS, node=node, step=step.get("step", ""))
            )

        values = _entries(text)
        ratios = {
            name: value
            for name, value in values.items()
            if name.startswith("overhead_") and name.endswith("_ratio")
        }
        if not ratios:
            findings.append(
                _finding(
                    "info",
                    "no memory overhead ratios in the run",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        for name, value in sorted(ratios.items()):
            metrics.append(
                _metric(
                    name, float(value), "ratio", node=node, step=step.get("step", "")
                )
            )
            prior_values = _prior_values(ctx["prior"], name)
            if len(prior_values) >= 2 and all(
                item is not None for item in prior_values
            ):
                deltas = [_change(value, item) for item in prior_values]
                if all(
                    delta is not None and abs(delta) > TOLERANCE for delta in deltas
                ):
                    findings.append(
                        _finding(
                            "warning",
                            f"{name}: {float(value):.3f}, changed {_changes(deltas)} "
                            f"from the last two runs ({prior_values[0]:.3f} and "
                            f"{prior_values[1]:.3f})",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
                else:
                    findings.append(
                        _finding(
                            "pass",
                            f"{name}: {float(value):.3f}, within {TOLERANCE:.0f}% "
                            "of the last two runs",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
            else:
                findings.append(
                    _finding(
                        "info",
                        f"{name}: {float(value):.3f}; not enough comparable history",
                        node=node,
                        step=step.get("step", ""),
                    )
                )
    if not findings:
        findings.append(_finding("info", ctx["test"] + " did not run"))
    return {"findings": findings, "metrics": metrics, "uses_history": True}
