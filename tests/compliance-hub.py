#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for compliance-hub.

Each spec is one hosted cluster control. A failed control is a failure,
because the hub is out of compliance. Skipped controls are info: the check did
not run. A step with no failed controls is a pass.
"""

import os
import xml.etree.ElementTree as ET

PASS = "hub compliance controls that ran passed"


def _cases(step_dir):
    path = os.path.join(step_dir or "", "junit.xml")
    if not step_dir or not os.path.isfile(path):
        return []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    cases = []
    for case in root.iter("testcase"):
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
    return cases


def _name(raw):
    name = raw.strip()
    for prefix in ("[It] ", "[BeforeSuite] ", "[AfterSuite] "):
        name = name.removeprefix(prefix)
    for suffix in (" [pass-fail]", "[pass-fail]"):
        name = name.replace(suffix, "")
    return name.strip()


def _finding(severity, message, **fields):
    item = {"severity": severity, "message": message}
    item.update(
        {key: value for key, value in fields.items() if value not in (None, "")}
    )
    return item


def analyze(ctx):
    findings = []
    steps = [step for step in ctx["current"]["steps"] if step.get("step") == "checker"]
    if not steps:
        findings.append(_finding("info", "compliance-hub did not run"))
        return {"findings": findings, "metrics": [], "uses_history": False}

    for step in steps:
        node = step.get("node") or step.get("sequence_label", "")
        cases = _cases((ctx["current"]["results"] or {}).get(step.get("dir")))
        if not cases:
            failed = step.get("status") in ("failed", "timeout", "error")
            findings.append(
                _finding(
                    "failure" if failed else "warning",
                    f"compliance checker failed: {step.get('reason') or 'no reason'}"
                    if failed
                    else "no JUnit report for the compliance checker",
                    node=node,
                    step=step.get("step", ""),
                )
            )
            continue

        failed = False
        skipped = []
        for raw_name, state, message in cases:
            name = _name(raw_name)
            if state == "skipped":
                skipped.append(name)
                continue
            if state != "failed":
                continue
            failed = True
            findings.append(
                _finding(
                    "failure",
                    f"{name}: {message}" if message else name,
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if skipped:
            findings.append(
                _finding(
                    "info",
                    "skipped: " + ", ".join(skipped),
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if not failed:
            findings.append(
                _finding("pass", PASS, node=node, step=step.get("step", ""))
            )
    return {"findings": findings, "metrics": [], "uses_history": False}
