#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for vm-storage.

The checkers boot a guest from a CDI root disk, stop the VM, start it again and
verify that the marker on the disk survived and that the guest rebooted rather
than resumed. A failed check is a failure because guest persistence is broken.
The first boot time is recorded as info; it depends on image pulls, so it is
not compared across runs.
"""

import os
import re
import xml.etree.ElementTree as ET

PASS = "guest storage persistence checks passed"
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


def _finding(severity, message, **fields):
    item = {"severity": severity, "message": message}
    item.update(
        {key: value for key, value in fields.items() if value not in (None, "")}
    )
    return item


def _entries(text):
    values = {}
    for match in ENTRY.finditer(text or ""):
        raw = match.group(2).strip()
        try:
            values[match.group(1)] = float(raw)
        except ValueError:
            values[match.group(1)] = raw
    return values


def analyze(ctx):
    findings = []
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
        boot = _entries(text).get("first_boot_seconds")
        if boot is not None:
            findings.append(
                _finding(
                    "info",
                    f"first boot took {float(boot):.1f} s",
                    node=node,
                    step=step.get("step", ""),
                )
            )
    if not findings:
        findings.append(_finding("info", ctx["test"] + " did not run"))
    return {"findings": findings, "metrics": [], "uses_history": False}
