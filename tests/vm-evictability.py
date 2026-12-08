#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for vm-evictability.

The checkers verify that a plain pod yields to an eviction and that the VM's
launcher pod is protected. A failed check is a failure because the eviction
protection is broken. The QoS classes, disruption budgets and the refusal text
are reported as info.
"""

import os
import re
import xml.etree.ElementTree as ET

PASS = "eviction protection checks passed"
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


def _short(value, limit=240):
    text = str(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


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

        values = _entries(text)
        if values.get("vm_pod_qos") and values.get("plain_pod_qos"):
            findings.append(
                _finding(
                    "info",
                    f"VM pod QoS {values['vm_pod_qos']}, plain pod QoS "
                    f"{values['plain_pod_qos']}",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("disruption_budgets"):
            findings.append(
                _finding(
                    "info",
                    "disruption budgets: " + _short(values["disruption_budgets"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("vm_eviction_refusal"):
            findings.append(
                _finding(
                    "info",
                    "VM eviction refused: " + _short(values["vm_eviction_refusal"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
    if not findings:
        findings.append(_finding("info", ctx["test"] + " did not run"))
    return {"findings": findings, "metrics": [], "uses_history": False}
