#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for vm-migration.

The checkers verify that a running VM moves to another node without rebooting.
A failed check is a failure because live migration is broken. Migration duration
and the guest pause estimate are recorded; a change of more than 20 percent from
both previous runs is a warning. The first boot time and the baseline staleness
are info only.
"""

import os
import re
import xml.etree.ElementTree as ET

PASS = "live migration checks passed"
TOLERANCE = 20.0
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
        for name, unit in (
            ("migration_seconds", "s"),
            ("pause_estimate_seconds", "s"),
            ("heartbeat_read_gaps_seconds", "s"),
            ("first_boot_seconds", "s"),
            ("baseline_staleness_seconds", "s"),
        ):
            if name in values:
                metrics.append(
                    _metric(
                        name,
                        float(values[name]),
                        unit,
                        node=node,
                        step=step.get("step", ""),
                    )
                )
        failures = values.get("heartbeat_failures")
        if failures:
            findings.append(
                _finding(
                    "warning",
                    f"{int(failures)} heartbeat read(s) failed during the migration",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        for name, label in (
            ("migration_seconds", "migration"),
            ("pause_estimate_seconds", "guest pause estimate"),
        ):
            value = values.get(name)
            if value is None:
                continue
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
                            f"{label} {float(value):.2f} s, changed {_changes(deltas)} "
                            f"from the last two runs ({prior_values[0]:.2f} and "
                            f"{prior_values[1]:.2f} s)",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
                else:
                    findings.append(
                        _finding(
                            "pass",
                            f"{label} {float(value):.2f} s, within {TOLERANCE:.0f}% "
                            "of the last two runs",
                            node=node,
                            step=step.get("step", ""),
                        )
                    )
            else:
                findings.append(
                    _finding(
                        "info",
                        f"{label} {float(value):.2f} s; not enough comparable history",
                        node=node,
                        step=step.get("step", ""),
                    )
                )
    if not findings:
        findings.append(_finding("info", ctx["test"] + " did not run"))
    return {"findings": findings, "metrics": metrics, "uses_history": True}
