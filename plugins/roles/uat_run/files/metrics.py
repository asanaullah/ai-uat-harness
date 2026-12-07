#!/usr/bin/env python3
# Assisted by Claude Code
"""Export the per-test status from analysis.json to a Pushgateway."""

import json
import os
import sys
import urllib.error
import urllib.request

LEVELS = ("pass", "info", "warning", "failure")
ORDER = {name: index for index, name in enumerate(LEVELS)}
PUSHGATEWAY = os.environ.get(
    "UAT_PUSHGATEWAY_URL",
    "http://uat-pushgateway.uat-runner.svc:9091",
)


def read_report(run_dir):
    path = os.path.join(run_dir, "analysis.json")
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as error:
        print(f"no analysis report at {path}: {error}")
        return None


def label(value):
    text = str(value)
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def status_lines(report):
    run = report.get("run", "")
    cluster = report.get("cluster", "")
    statuses = {}
    for test in report.get("tests") or []:
        name = test.get("test", "")
        for finding in test.get("findings") or []:
            severity = finding.get("severity")
            if severity not in ORDER:
                continue
            node = finding.get("node", "")
            key = (name, node)
            statuses[key] = max(statuses.get(key, 0), ORDER[severity])
    lines = ["# TYPE uat_test_status gauge"]
    for (test, node), order in sorted(statuses.items()):
        lines.append(
            "uat_test_status"
            f'{{test="{label(test)}",node="{label(node)}",'
            f'level="{LEVELS[order]}",cluster="{label(cluster)}",'
            f'run="{label(run)}"}} 1'
        )
    return lines


def main():
    if len(sys.argv) < 2:
        print("Usage: metrics.py <run-dir>", file=sys.stderr)
        return 2
    report = read_report(sys.argv[1])
    if report is None:
        return 0
    lines = status_lines(report)
    body = ("\n".join(lines) + "\n").encode()
    url = PUSHGATEWAY.rstrip("/") + "/metrics/job/uat-harness"
    request = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "text/plain"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            print(
                f"exported {len(lines) - 1} test statuses to {url}: {response.status}"
            )
    except (urllib.error.URLError, OSError) as error:
        print(f"could not export to {url}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
