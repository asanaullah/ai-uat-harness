#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for fips-image.

The scan runs check-payload over the configured images. With no images it
builds three control binaries and scans those instead. A pull failure or a
control build failure is a failure. A nonzero scan exit on a configured image
is a failure too. A control scan exit is not judged, because the upstream
control is expected to report non-FIPS binaries. A clean scan is a pass.
"""

import glob
import os
import re
import xml.etree.ElementTree as ET

SECTION = re.compile(r"^#{16} (.+)$")
EXIT = re.compile(r"^exit=(\d+)$")
PULL = re.compile(r"^could not pull: (.+)$")
BUILD = re.compile(r"^build (\S+) failed$", re.MULTILINE)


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


def _log_text(log_dir):
    if not log_dir:
        return ""
    parts = []
    for path in sorted(glob.glob(os.path.join(log_dir, "*.log"))):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                parts.append(f.read())
        except OSError:
            continue
    return "\n".join(parts)


def _sections(text):
    sections = []
    current = None
    for line in text.splitlines():
        match = SECTION.match(line)
        if match:
            if current is not None:
                sections.append(current)
            current = {
                "name": match.group(1).strip(),
                "exit": None,
                "pull": None,
                "lines": [],
            }
            continue
        if current is None:
            continue
        match = EXIT.match(line)
        if match:
            current["exit"] = int(match.group(1))
            continue
        match = PULL.match(line)
        if match:
            current["pull"] = match.group(1).strip()
            continue
        current["lines"].append(line)
    if current is not None:
        sections.append(current)
    return sections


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
        findings.append(_finding("info", "fips-image did not run"))
        return {"findings": findings, "metrics": [], "uses_history": False}

    for step in steps:
        node = step.get("node") or step.get("sequence_label", "")
        cases = _cases((ctx["current"]["results"] or {}).get(step.get("dir")))
        case = next((item for item in cases if item[0].startswith("[It]")), None)
        if case and case[1] == "skipped":
            findings.append(
                _finding(
                    "info",
                    case[2] or "fips-image skipped",
                    node=node,
                    step=step.get("step", ""),
                )
            )
            continue

        text = _log_text((ctx["current"]["logs"] or {}).get(step.get("dir")))
        specific = []
        for kind in BUILD.findall(text):
            specific.append(
                _finding(
                    "failure",
                    f"control {kind} failed to build",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        for section in _sections(text):
            name = section["name"]
            if name.startswith("control-"):
                specific.append(
                    _finding(
                        "pass",
                        f"{name} built; scan exit {section['exit']} not judged"
                        if section["exit"] is not None
                        else f"{name} built",
                        node=node,
                        step=step.get("step", ""),
                    )
                )
                continue
            if section["pull"]:
                specific.append(
                    _finding(
                        "failure",
                        f"{name}: could not pull: {section['pull']}",
                        node=node,
                        step=step.get("step", ""),
                    )
                )
            elif section["exit"] is None:
                specific.append(
                    _finding(
                        "info",
                        f"{name}: no scan result",
                        node=node,
                        step=step.get("step", ""),
                    )
                )
            elif section["exit"] != 0:
                detail = next(
                    (line.strip() for line in section["lines"] if line.strip()), ""
                )
                specific.append(
                    _finding(
                        "failure",
                        f"{name}: scan exit {section['exit']}"
                        + (f": {detail}" if detail else ""),
                        node=node,
                        step=step.get("step", ""),
                    )
                )
            else:
                specific.append(
                    _finding(
                        "pass",
                        f"{name}: FIPS scan clean",
                        node=node,
                        step=step.get("step", ""),
                    )
                )

        failed = any(item["severity"] == "failure" for item in specific)
        if case and case[1] == "failed" and not failed:
            findings.append(
                _finding(
                    "failure",
                    f"{case[0].replace('[It] ', '').replace(' [pass-fail]', '')}: "
                    f"{case[2] or 'the scan failed'}",
                    node=node,
                    step=step.get("step", ""),
                )
            )
            continue
        if not specific:
            findings.append(
                _finding(
                    "info",
                    "no scan sections in the logs",
                    node=node,
                    step=step.get("step", ""),
                )
            )
            continue
        findings.extend(specific)
    return {"findings": findings, "metrics": [], "uses_history": False}
