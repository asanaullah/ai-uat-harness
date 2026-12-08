#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for component.

Sanity checks are critical: a GPU, CPU, memory, NVLink or PCIe mismatch means
the node is not the node the cluster spec describes. Ideal configuration checks
are warnings: hugepages, C-states, idle governor and transparent hugepages are
gaps that matter under load but do not break a run.
"""

import os
import xml.etree.ElementTree as ET

SANITY = "Sanity Checks"
IDEAL = "Ideal Configuration"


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


def _finding(severity, message, **fields):
    item = {"severity": severity, "message": message}
    item.update({key: value for key, value in fields.items() if value})
    return item


def analyze(ctx):
    findings = []
    steps = [
        step for step in ctx["current"]["steps"] if step.get("step") == "test-runner"
    ]
    for step in steps:
        node = step.get("node") or step.get("sequence_label", "")
        step_dir = (ctx["current"]["results"] or {}).get(step.get("dir"))
        cases = _cases(step_dir)
        if not cases:
            failed = step.get("status") in ("failed", "timeout", "error")
            findings.append(
                _finding(
                    "failure" if failed else "warning",
                    f"component pod failed: {step.get('reason') or 'no reason'}"
                    if failed
                    else "no JUnit report for this node",
                    node=node,
                    step=step.get("step", ""),
                )
            )
            continue

        sanity_failed = False
        ideal_failed = False
        skipped = []
        for name, state, message in cases:
            if state == "skipped":
                skipped.append(name)
                continue
            if state != "failed":
                continue
            if SANITY in name:
                sanity_failed = True
                findings.append(
                    _finding(
                        "failure",
                        message or name,
                        node=node,
                        step=step.get("step", ""),
                    )
                )
            else:
                ideal_failed = True
                findings.append(
                    _finding(
                        "warning",
                        message or name,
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
        if not sanity_failed:
            findings.append(
                _finding(
                    "pass",
                    "sanity checks that ran match the cluster spec",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if not ideal_failed:
            findings.append(
                _finding(
                    "pass",
                    "ideal configuration checks passed",
                    node=node,
                    step=step.get("step", ""),
                )
            )
    if not steps:
        findings.append(_finding("info", "component did not run"))
    return {"findings": findings, "metrics": [], "uses_history": False}
