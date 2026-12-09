#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for vm-secondary-ipam.

The checkers fill a secondary network's address pool, verify that the next
claim and a container are refused with a legible reason, and verify that a freed
address is handed to the waiting container. A failed check is a failure because
the secondary IPAM is not accounting for addresses correctly. The granted
address, the refusal point and the refusal text are reported as info.
"""

import os
import re
import xml.etree.ElementTree as ET

PASS = "secondary-network IPAM checks passed"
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
        if values.get("granted_addresses"):
            findings.append(
                _finding(
                    "info",
                    "granted addresses: " + _short(values["granted_addresses"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("refused_at_claimant"):
            findings.append(
                _finding(
                    "info",
                    f"refused the next claim at address {values['refused_at_claimant']}",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("refusal_reason"):
            findings.append(
                _finding(
                    "info",
                    "refusal reason: " + _short(values["refusal_reason"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("container_refusal_reason"):
            findings.append(
                _finding(
                    "info",
                    "container refusal reason: "
                    + _short(values["container_refusal_reason"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
        if values.get("container_took_address"):
            findings.append(
                _finding(
                    "info",
                    "container took address " + str(values["container_took_address"]),
                    node=node,
                    step=step.get("step", ""),
                )
            )
    if not findings:
        findings.append(_finding("info", ctx["test"] + " did not run"))
    return {"findings": findings, "metrics": [], "uses_history": False}
