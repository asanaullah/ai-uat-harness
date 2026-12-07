#!/usr/bin/env python3
# Assisted by Claude Code
"""Alert adapter for tls-traffic.

The test runs 200 sequential handshakes, a 1000 connection burst and a three
cycle storm against a throwaway etcd. A failed handshake is a failure. The
burst rate is compared with the two previous runs; a change of more than
TOLERANCE percent from both is a warning. A skipped run, when the cluster has
no local etcd, is info.
"""

import glob
import os
import re
import xml.etree.ElementTree as ET

TOLERANCE = 20.0
HANDSHAKES = re.compile(
    r"TLS handshakes: sequential=(?P<sequential>\d+) "
    r"failures=(?P<sequential_failures>\d+) in (?P<sequential_time>[^;]+); "
    r"burst=(?P<burst>\d+) failures=(?P<burst_failures>\d+) in "
    r"(?P<burst_time>[^(]+)\((?P<rate>[\d.]+)/s\)"
)
STORM = re.compile(
    r"TLS storm: cycles=(?P<cycles>\d+) connections=(?P<connections>\d+) "
    r"failures=(?P<storm_failures>\d+) in (?P<storm_time>.+)"
)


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


def _summary(text):
    handshakes = HANDSHAKES.search(text)
    if handshakes is None:
        return None
    storm = STORM.search(text)
    return {
        "rate": float(handshakes.group("rate")),
        "sequential_failures": int(handshakes.group("sequential_failures")),
        "burst_failures": int(handshakes.group("burst_failures")),
        "storm_failures": int(storm.group("storm_failures")) if storm else 0,
    }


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


def _rate(view):
    step = next((item for item in view["steps"] if item.get("step") == "checker"), None)
    if step is None:
        return None
    summary = _summary(_log_text((view["logs"] or {}).get(step.get("dir"))))
    return summary["rate"] if summary else None


def analyze(ctx):
    findings = []
    metrics = []
    current = ctx["current"]
    prior = ctx["prior"]
    step = next(
        (item for item in current["steps"] if item.get("step") == "checker"), None
    )
    if step is None:
        findings.append(_finding("info", "tls-traffic did not run"))
        return {"findings": findings, "metrics": metrics, "uses_history": False}

    node = step.get("node") or step.get("sequence_label", "")
    cases = _cases((current["results"] or {}).get(step.get("dir")))
    case = next((item for item in cases if item[0].startswith("[It]")), None)
    if case and case[1] == "skipped":
        findings.append(
            _finding(
                "info",
                case[2] or "tls-traffic skipped",
                node=node,
                step=step.get("step", ""),
            )
        )
        return {"findings": findings, "metrics": metrics, "uses_history": False}
    if case and case[1] == "failed":
        findings.append(
            _finding(
                "failure",
                f"{case[0].replace('[It] ', '').replace(' [pass-fail]', '')}: "
                f"{case[2] or 'the handshake test failed'}",
                node=node,
                step=step.get("step", ""),
            )
        )
        return {"findings": findings, "metrics": metrics, "uses_history": False}

    summary = _summary(_log_text((current["logs"] or {}).get(step.get("dir"))))
    if summary is None:
        failed = step.get("status") in ("failed", "timeout", "error")
        findings.append(
            _finding(
                "failure" if failed else "info",
                f"tls-traffic failed: {step.get('reason') or 'no reason'}"
                if failed
                else "no handshake summary in the logs",
                node=node,
                step=step.get("step", ""),
            )
        )
        return {"findings": findings, "metrics": metrics, "uses_history": False}

    failures = (
        summary["sequential_failures"]
        + summary["burst_failures"]
        + summary["storm_failures"]
    )
    if failures:
        findings.append(
            _finding(
                "failure",
                f"{failures} handshakes failed "
                f"(sequential {summary['sequential_failures']}, "
                f"burst {summary['burst_failures']}, "
                f"storm {summary['storm_failures']})",
                node=node,
                step=step.get("step", ""),
            )
        )
        return {"findings": findings, "metrics": metrics, "uses_history": False}

    rate = summary["rate"]
    metrics.append(_metric("tls_burst_rate", rate, "handshakes/s", node=node))
    prior_rates = [_rate(view) for view in prior]
    if len(prior_rates) >= 2 and all(item is not None for item in prior_rates):
        deltas = [_change(rate, item) for item in prior_rates]
        if all(item is not None and abs(item) > TOLERANCE for item in deltas):
            findings.append(
                _finding(
                    "warning",
                    f"{rate:.0f}/s, changed {_changes(deltas)} from the last two "
                    f"runs ({prior_rates[0]:.0f} and {prior_rates[1]:.0f}/s)",
                    node=node,
                    step=step.get("step", ""),
                )
            )
        else:
            findings.append(
                _finding(
                    "pass",
                    f"{rate:.0f}/s, within {TOLERANCE:.0f}% of the last two runs "
                    f"({prior_rates[0]:.0f} and {prior_rates[1]:.0f}/s)",
                    node=node,
                    step=step.get("step", ""),
                )
            )
    else:
        findings.append(
            _finding(
                "info",
                f"{rate:.0f}/s; not enough comparable history",
                node=node,
                step=step.get("step", ""),
            )
        )
    return {"findings": findings, "metrics": metrics, "uses_history": True}
