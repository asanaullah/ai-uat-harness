#!/usr/bin/env python3
# Assisted by Claude Code
"""Compare a run's quantitative results with the two previous runs of each test.

The script runs on the control side after summarize.py, so every run directory
has steps.json, results and logs. For each test in the current run it loads
tests/<test>.py, passes the current run view and the two most recent earlier
runs containing that test, and collects the findings and metrics the adapter
returns. The adapter owns all parsing, thresholds and severities. This script
only builds the views, finds the history, calls the adapter and writes the
report. The run's status and summary.txt stay with summarize.py.

An adapter is optional. A test without one is listed as skipped.

Usage: analyze.py <run-dir> [--tests-dir DIR] [--runs-dir DIR]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import traceback
from datetime import UTC, datetime

SEVERITIES = ("failure", "warning", "info", "pass")
SEVERITY_ORDER = {name: index for index, name in enumerate(SEVERITIES)}


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_cluster(run_dir):
    """The node componentValidation from the run's compiled cluster spec."""
    path = os.path.join(run_dir, "meta", "cluster.yaml")
    if not os.path.isfile(path):
        return {}
    try:
        import yaml
    except ImportError:
        return {}
    try:
        with open(path) as f:
            data = yaml.safe_load(f) or {}
    except (OSError, ValueError):
        return {}
    nodes = (data.get("spec") or {}).get("nodes") or []
    return {
        node.get("name"): node.get("componentValidation") or {}
        for node in nodes
        if node.get("name")
    }


def load_run(run_dir, test):
    """A run limited to one test, with the path of each step's results and logs."""
    meta = read_json(os.path.join(run_dir, "meta", "run.json"), {}) or {}
    steps = read_json(os.path.join(run_dir, "steps.json"), []) or []
    records = []
    tests_dir = os.path.join(run_dir, "tests")
    if os.path.isdir(tests_dir):
        for name in sorted(os.listdir(tests_dir)):
            if name.endswith(".json"):
                record = read_json(os.path.join(tests_dir, name), {})
                if isinstance(record, dict):
                    records.append(record)
    roles = {
        item.get("namespace"): item.get("role") for item in meta.get("namespaces") or []
    }
    results, logs = {}, {}
    for step in steps:
        dir_name = step.get("dir")
        if not dir_name:
            continue
        role = roles.get(step.get("namespace"))
        if role:
            path = os.path.join(run_dir, "results", role, dir_name)
            results[dir_name] = path if os.path.isdir(path) else None
        path = os.path.join(run_dir, "logs", dir_name)
        logs[dir_name] = path if os.path.exists(path) else None
    return {
        "id": meta.get("run_id") or os.path.basename(run_dir),
        "dir": run_dir,
        "meta": meta,
        "cluster": load_cluster(run_dir),
        "tests": records,
        "test_records": [r for r in records if r.get("test") == test],
        "steps": [s for s in steps if s.get("test") == test],
        "all_steps": steps,
        "results": results,
        "logs": logs,
    }


def history(runs_dir, current, current_id, cluster):
    """Completed runs of the same cluster, newest first, with their step records."""
    found = []
    for name in os.listdir(runs_dir):
        path = os.path.join(runs_dir, name)
        if name == current or not os.path.isdir(path):
            continue
        meta = read_json(os.path.join(path, "meta", "run.json"))
        steps = read_json(os.path.join(path, "steps.json"))
        if not isinstance(meta, dict) or not isinstance(steps, list):
            continue
        if current_id and meta.get("run_id") == current_id:
            continue
        if meta.get("cluster") != cluster:
            continue
        found.append((meta.get("started") or name, name, steps))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return found


def prior_runs(found, test, count=2):
    """The newest runs that contain the test, up to count."""
    picked = []
    for _, name, steps in found:
        if any(step.get("test") == test for step in steps):
            picked.append(name)
            if len(picked) == count:
                break
    return picked


def load_adapter(path, test):
    module_name = "uat_adapter_" + "".join(
        char if char.isalnum() else "_" for char in test
    )
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not callable(getattr(module, "analyze", None)):
        raise TypeError(f"{path} has no analyze(ctx) function")
    return module


def collect(result, test):
    """Validate an adapter result and attach the test name."""
    findings, metrics = [], []
    for item in (result or {}).get("findings") or []:
        severity = item.get("severity")
        if severity not in SEVERITY_ORDER:
            findings.append(
                {
                    "severity": "warning",
                    "test": test,
                    "message": f"adapter returned an unknown severity {severity!r}",
                }
            )
            continue
        finding = dict(item)
        finding["test"] = test
        findings.append(finding)
    for item in (result or {}).get("metrics") or []:
        metric = dict(item)
        metric["test"] = test
        metrics.append(metric)
    return findings, metrics


def text_report(report):
    alerts = (
        f"alerts   {report['counts']['failure']} failure, "
        f"{report['counts']['warning']} warning, "
        f"{report['counts']['info']} info, {report['counts']['pass']} pass"
    )
    lines = [
        f"run      {report['run']}",
        f"cluster  {report['cluster']}",
        alerts,
        "",
    ]
    for item in report["tests"]:
        if not item.get("findings"):
            continue
        prior = ", ".join(item.get("prior") or []) or "none"
        lines.append(f"{item['test']}  (prior: {prior})")
        for finding in sorted(
            item["findings"], key=lambda f: SEVERITY_ORDER.get(f["severity"], 99)
        ):
            where = " ".join(
                str(finding[key])
                for key in ("node", "step", "metric")
                if finding.get(key)
            )
            prefix = f"  {finding['severity'].upper():7}"
            if where:
                prefix += f" {where}:"
            lines.append(f"{prefix} {finding['message']}")
        lines.append("")
    if report["skipped"]:
        lines.append("skipped (no adapter): " + ", ".join(report["skipped"]))
    return "\n".join(lines).rstrip() + "\n"


def usage_error(message):
    print(f"analyze.py: {message}", file=sys.stderr)
    return 2


def main():
    parser = argparse.ArgumentParser(
        description="Compare test results with earlier runs."
    )
    parser.add_argument("run_dir")
    parser.add_argument("--tests-dir")
    parser.add_argument("--runs-dir")
    args = parser.parse_args()

    run_dir = os.path.abspath(args.run_dir)
    runs_dir = os.path.abspath(args.runs_dir or os.path.dirname(run_dir))
    tests_dir = os.path.abspath(
        args.tests_dir or os.path.join(os.path.dirname(runs_dir), "tests")
    )
    if not os.path.isfile(os.path.join(run_dir, "steps.json")):
        return usage_error(f"{run_dir} has no steps.json")
    if not os.path.isdir(tests_dir):
        return usage_error(f"{tests_dir} is not a directory")

    meta = read_json(os.path.join(run_dir, "meta", "run.json"), {}) or {}
    cluster = meta.get("cluster", "")
    found = history(runs_dir, os.path.basename(run_dir), meta.get("run_id"), cluster)

    records = []
    tests_path = os.path.join(run_dir, "tests")
    if os.path.isdir(tests_path):
        for name in sorted(os.listdir(tests_path)):
            if name.endswith(".json"):
                record = read_json(os.path.join(tests_path, name), {})
                if isinstance(record, dict) and record.get("test"):
                    records.append(record)
    if not records:
        records = [
            {"test": test}
            for test in sorted(
                {
                    step.get("test")
                    for step in read_json(os.path.join(run_dir, "steps.json"), []) or []
                    if step.get("test")
                }
            )
        ]

    report = {
        "run": meta.get("run_id") or os.path.basename(run_dir),
        "cluster": cluster,
        "started": meta.get("started", ""),
        "analyzed": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "history": len(found),
        "tests": [],
        "skipped": [],
        "counts": {name: 0 for name in SEVERITIES},
    }

    seen = set()
    for record in sorted(records, key=lambda item: item.get("test_id", 0)):
        test = record["test"]
        if test in seen:
            continue
        seen.add(test)
        adapter_path = os.path.join(tests_dir, f"{test}.py")
        if not os.path.isfile(adapter_path):
            report["skipped"].append(test)
            continue
        current = load_run(run_dir, test)
        prior = [
            load_run(os.path.join(runs_dir, name), test)
            for name in prior_runs(found, test)
        ]
        entry = {
            "test": test,
            "adapter": adapter_path,
            "prior": [view["id"] for view in prior],
            "findings": [],
            "metrics": [],
        }
        try:
            module = load_adapter(adapter_path, test)
            result = module.analyze({"test": test, "current": current, "prior": prior})
            findings, metrics = collect(result, test)
            entry["findings"] = findings
            entry["metrics"] = metrics
            if (result or {}).get("uses_history", True) and len(prior) < 2:
                entry["findings"].append(
                    {
                        "severity": "info",
                        "test": test,
                        "message": (
                            f"only {len(prior)} previous run"
                            f"{'' if len(prior) == 1 else 's'} contains this test; "
                            "drift was not checked"
                        ),
                    }
                )
            if not entry["findings"]:
                entry["findings"].append(
                    {
                        "severity": "info",
                        "test": test,
                        "message": "analysis returned no findings",
                    }
                )
        except Exception as error:  # noqa: BLE001
            entry["error"] = traceback.format_exc()
            entry["findings"].append(
                {
                    "severity": "warning",
                    "test": test,
                    "message": f"analysis failed: {type(error).__name__}: {error}",
                }
            )
        for finding in entry["findings"]:
            report["counts"][finding["severity"]] += 1
        report["tests"].append(entry)

    text = text_report(report)
    with open(os.path.join(run_dir, "analysis.json"), "w") as f:
        json.dump(report, f, indent=2)
    with open(os.path.join(run_dir, "analysis.txt"), "w") as f:
        f.write(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
