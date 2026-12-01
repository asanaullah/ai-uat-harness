#!/usr/bin/env bash
# Assisted by Claude Code
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: ./setup/schedule.sh -c clusters/<cluster>.yml (-b <batch> | -t <tests>) -g <url> -G <ref> [options] [-- ansible-playbook options]
       ./setup/schedule.sh -a -S

Creates or updates a Deployment that starts this deploy.sh command on a
schedule:
  ./deploy.sh -c <cluster> [-b <batch>] [-t <tests>] [options] -p -k [-a]

The Deployment runs in uat-runner, or in uat-admin-runner with -a, as
uat-scheduler-sa. It clones -g at -G and refreshes that checkout before every
trigger. The runner pod clones the same URL and ref, so deploy.sh does not copy
the source into it. The runner pod does the work on the results PVC. Copy a
finished run back later with deploy.sh -F.

Options:
  -c FILE     cluster config (required, inside this repository)
  -b FILE     batch playbook (inside this repository)
  -t LIST     tests to run, comma-separated
  -m MODE     node, serial, pairs or project
  -f POLICY   continue, skipTest or abort
  -n NODES    only these nodes, comma-separated
  -a          admin mode: uat-admin-runner, and -a in the command
  -e EVERY    run interval: 24h (default), 6h, 30m, 3600s
  -g URL      git repository both pods clone (required, http or https)
  -G REF      branch, tag or commit both pods use (required)
  -i IMAGE    runner image (default: registry.access.redhat.com/ubi9/python-311:latest)
  -C CONTEXT  oc context for the target cluster (default: current context)
  -R          run once when the Deployment starts
  -p          accepted for familiarity; the scheduled command always uses -p
  -S          stop the scheduler in the target namespace and delete its
              scheduled runner pods
  -h          show this help

The first run is at the next whole interval after UTC midnight. With the
default 24h that is 00:00 UTC. The Deployment runs one trigger at a time and
does not wait for the run itself.
EOF
}

stop_scheduler() {
  echo "=== stopping $namespace/$name ==="
  oc delete deployment "$name" -n "$namespace" --ignore-not-found --cascade=foreground --wait=true >/dev/null
  oc wait --for=delete pod -l app="$name" -n "$namespace" --timeout=60s >/dev/null 2>&1 || true
  local pods
  pods="$(oc get pods -n "$namespace" -l uat/role=runner -o json 2>/dev/null |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(p["metadata"]["name"] for p in d.get("items", []) if p["metadata"].get("labels", {}).get("uat/run", "").startswith("scheduled_")))' || true)"
  if [ -n "$pods" ]; then
    while IFS= read -r pod; do
      [ -n "$pod" ] || continue
      echo "  deleting scheduled runner pod $pod"
      oc delete pod "$pod" -n "$namespace" --ignore-not-found >/dev/null
    done <<< "$pods"
  fi
  echo "=== stopped $namespace/$name ==="
}

every=24h
admin=false
run_now=false
stop=false
repo=""
ref=""
context=""
image="registry.access.redhat.com/ubi9/python-311:latest"
cluster=""
batch=""
tests=""
mode=""
policy=""
nodes=""

while getopts "c:b:t:m:f:n:ae:g:G:i:C:RpSh" opt; do
  case "$opt" in
    c) cluster="$OPTARG" ;;
    b) batch="$OPTARG" ;;
    t) tests="$OPTARG" ;;
    m) mode="$OPTARG" ;;
    f) policy="$OPTARG" ;;
    n) nodes="$OPTARG" ;;
    a) admin=true ;;
    e) every="$OPTARG" ;;
    g) repo="$OPTARG" ;;
    G) ref="$OPTARG" ;;
    i) image="$OPTARG" ;;
    C) context="$OPTARG" ;;
    R) run_now=true ;;
    p) ;;
    S) stop=true ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
ansible_args=("$@")

if [ -n "$context" ]; then
  command oc config get-contexts "$context" -o name >/dev/null 2>&1 ||
    { echo "oc context not found: $context" >&2; exit 2; }
  oc() { command oc --context "$context" "$@"; }
else
  oc() { command oc "$@"; }
fi

if $admin; then
  namespace=uat-admin-runner
  admin_arg="-a "
else
  namespace=uat-runner
  admin_arg=""
fi
service_account=uat-scheduler-sa
name=uat-scheduled

if $stop; then
  oc get namespace "$namespace" >/dev/null 2>&1 ||
    { echo "namespace not found: $namespace" >&2; exit 2; }
  oc auth can-i delete deployments.apps -n "$namespace" >/dev/null 2>&1 ||
    { echo "you need delete on deployments in $namespace; update the uat-harness RBAC" >&2; exit 2; }
  stop_scheduler
  exit 0
fi

[ -n "$cluster" ] || { echo "-c is required" >&2; usage >&2; exit 2; }
[ -n "$batch" ] || [ -n "$tests" ] || { echo "give -b or -t" >&2; usage >&2; exit 2; }

repo_dir="$(cd "$(dirname "$(realpath "$0")")/.." && pwd)"
cd "$repo_dir"

[ -f "$cluster" ] || { echo "cluster config not found: $cluster" >&2; exit 2; }
[ -z "$batch" ] || [ -f "$batch" ] || { echo "batch not found: $batch" >&2; exit 2; }
for t in ${tests//,/ }; do
  [ -f "tests/$t.yml" ] || { echo "no such test: tests/$t.yml" >&2; exit 2; }
done

cluster_abs="$(realpath "$cluster")"
case "$cluster_abs" in
  "$repo_dir"/*) cluster_rel="${cluster_abs#"$repo_dir"/}" ;;
  *) echo "with a scheduled run, -c must be inside this repository" >&2; exit 2 ;;
esac
if [ -n "$batch" ]; then
  batch_abs="$(realpath "$batch")"
  case "$batch_abs" in
    "$repo_dir"/*) batch_rel="${batch_abs#"$repo_dir"/}" ;;
    *) echo "with a scheduled run, -b must be inside this repository" >&2; exit 2 ;;
  esac
fi

parse_every() {
  local value="$1" number unit
  case "$value" in
    *d) number="${value%d}"; unit=86400 ;;
    *h) number="${value%h}"; unit=3600 ;;
    *m) number="${value%m}"; unit=60 ;;
    *s) number="${value%s}"; unit=1 ;;
    *) echo "interval must look like 6h, 30m, 1d or 3600s: $value" >&2; return 1 ;;
  esac
  case "$number" in
    ''|*[!0-9]*) echo "interval must start with a whole number: $value" >&2; return 1 ;;
  esac
  echo $((number * unit))
}
interval_seconds="$(parse_every "$every")"
[ "$interval_seconds" -gt 0 ] || { echo "interval must be greater than zero" >&2; exit 2; }

[ -n "$repo" ] || { echo "-g is required" >&2; usage >&2; exit 2; }
[ -n "$ref" ] || { echo "-G is required" >&2; usage >&2; exit 2; }
case "$repo" in
  http://*|https://*) ;;
  *) echo "-g must be an http or https URL the pods can clone: $repo" >&2; exit 2 ;;
esac

oc get namespace "$namespace" >/dev/null 2>&1 ||
  { echo "namespace not found: $namespace" >&2; exit 2; }
oc get serviceaccount "$service_account" -n "$namespace" >/dev/null 2>&1 ||
  { echo "service account not found: $namespace/$service_account; apply setup/uat-admin.yaml or update the uat-harness chart" >&2; exit 2; }
oc auth can-i create deployments.apps -n "$namespace" >/dev/null 2>&1 &&
  oc auth can-i patch deployments.apps -n "$namespace" >/dev/null 2>&1 &&
  oc auth can-i delete deployments.apps -n "$namespace" >/dev/null 2>&1 ||
  { echo "you need create, patch and delete on deployments in $namespace; update the uat-harness RBAC" >&2; exit 2; }

command="./deploy.sh -c $(printf %q "$cluster_rel")"
[ -z "$batch" ] || command+=" -b $(printf %q "$batch_rel")"
[ -z "$tests" ] || command+=" -t $(printf %q "$tests")"
[ -z "$mode" ] || command+=" -m $(printf %q "$mode")"
[ -z "$policy" ] || command+=" -f $(printf %q "$policy")"
[ -z "$nodes" ] || command+=" -n $(printf %q "$nodes")"
$admin && command+=" -a"
command+=" -g $(printf %q "$repo") -G $(printf %q "$ref")"
command+=" -p -k"
if [ ${#ansible_args[@]} -gt 0 ]; then
  command+=" --"
  for a in "${ansible_args[@]}"; do
    command+=" $(printf %q "$a")"
  done
fi

manifest="$(python3 - "$namespace" "$service_account" "$repo" "$ref" "$interval_seconds" "$run_now" "$command" "$image" <<'PYMANIFEST'
import json
import sys

namespace, service_account, repo, ref, interval, run_now, command, image = sys.argv[1:9]

script = r'''set -euo pipefail
export HOME=/tmp
export PATH="$HOME/.local/bin:$PATH"
export PYTHONUNBUFFERED=1

echo "=== installing ansible-core and the kubernetes library ==="
python3 -m pip install --quiet "ansible-core~=2.18.0" "kubernetes~=34.1"

echo "=== cloning ${REPO_URL} ${REPO_REF} ==="
rm -rf /src/repo
git init -q /src/repo
cd /src/repo
git remote add origin "$REPO_URL"
git fetch --depth 1 origin "$REPO_REF"
git checkout -q --detach FETCH_HEAD

export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible-galaxy collection install -r requirements.yml -p collections

mkdir -p /tmp/runs
export UAT_RUNS_DIR=/tmp/runs
run_now="${RUN_NOW:-false}"

while true; do
  if [ "$run_now" = true ]; then
    run_now=false
  else
    now=$(date +%s)
    base=$(( now - now % 86400 ))
    next=$(( base + ((now - base) / INTERVAL_SECONDS + 1) * INTERVAL_SECONDS ))
    wait=$(( next - now ))
    echo "=== next trigger at $(date -u -d "@$next" '+%Y-%m-%d %H:%M:%S UTC') (${wait}s) ==="
    sleep "$wait"
  fi

  echo "=== trigger started $(date -u '+%Y-%m-%d %H:%M:%S UTC') ==="
  if git fetch --depth 1 origin "$REPO_REF" && git checkout -q --force --detach FETCH_HEAD; then
    git clean -qfdx -e collections
    ansible-galaxy collection install -r requirements.yml -p collections >/dev/null
  else
    echo "=== could not refresh ${REPO_REF}; using the checked-out revision ==="
  fi

  # Remove the previous scheduled runner pod once it has finished. If one is
  # still running, skip this trigger instead of starting a second run.
  if ! python3 - "$POD_NAMESPACE" <<'PY'
import sys
from kubernetes import client, config

config.load_incluster_config()
core = client.CoreV1Api()
namespace = sys.argv[1]
active = []
for pod in core.list_namespaced_pod(namespace, label_selector="uat/role=runner").items:
    run = (pod.metadata.labels or {}).get("uat/run", "")
    if not run.startswith("scheduled_"):
        continue
    phase = pod.status.phase or ""
    if phase in ("Succeeded", "Failed"):
        core.delete_namespaced_pod(pod.metadata.name, namespace)
        print(f"deleted finished runner pod {pod.metadata.name}")
    elif phase in ("Pending", "Running"):
        active.append(pod.metadata.name)
if active:
    print("previous scheduled run still running: " + ", ".join(active))
    sys.exit(10)
PY
  then
    echo "=== skipping this trigger because a previous run is still active ==="
    continue
  fi

  if eval "$DEPLOY_COMMAND"; then
    echo "=== trigger finished $(date -u '+%Y-%m-%d %H:%M:%S UTC') ==="
  else
    status=$?
    echo "=== trigger failed with exit code ${status} at $(date -u '+%Y-%m-%d %H:%M:%S UTC') ==="
  fi
done
'''

manifest = {
    "apiVersion": "apps/v1",
    "kind": "Deployment",
    "metadata": {
        "name": "uat-scheduled",
        "namespace": namespace,
        "labels": {
            "app.kubernetes.io/managed-by": "uat-harness",
            "uat/role": "scheduler",
        },
    },
    "spec": {
        "replicas": 1,
        "strategy": {"type": "Recreate"},
        "selector": {"matchLabels": {"app": "uat-scheduled"}},
        "template": {
            "metadata": {
                "labels": {
                    "app": "uat-scheduled",
                    "app.kubernetes.io/managed-by": "uat-harness",
                    "uat/role": "scheduler",
                },
            },
            "spec": {
                "serviceAccountName": service_account,
                "terminationGracePeriodSeconds": 30,
                "containers": [
                    {
                        "name": "scheduler",
                        "image": image,
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["bash", "-c", script],
                        "volumeMounts": [
                            {"name": "src", "mountPath": "/src"},
                        ],
                        "env": [
                            {"name": "REPO_URL", "value": repo},
                            {"name": "REPO_REF", "value": ref},
                            {"name": "INTERVAL_SECONDS", "value": interval},
                            {"name": "RUN_NOW", "value": "true" if run_now == "true" else "false"},
                            {"name": "UAT_RUN_ID_PREFIX", "value": "scheduled_"},
                            {"name": "POD_NAMESPACE", "valueFrom": {"fieldRef": {"fieldPath": "metadata.namespace"}}},
                            {"name": "DEPLOY_COMMAND", "value": command},
                        ],
                        "resources": {
                            "requests": {"cpu": "1", "memory": "2Gi"},
                            "limits": {"cpu": "4", "memory": "4Gi"},
                        },
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "capabilities": {"drop": ["ALL"]},
                        },
                    }
                ],
                "volumes": [
                    {"name": "src", "emptyDir": {}},
                ],
            },
        },
    },
}
print(json.dumps(manifest, indent=2))
PYMANIFEST
)"

echo "=== applying Deployment $namespace/$name ==="
stop_scheduler
printf '%s\n' "$manifest" | oc apply -f -
oc wait --for=condition=Available "deployment/$name" -n "$namespace" --timeout=300s

if $run_now; then
  first="at start"
else
  now_epoch=$(date +%s)
  base=$(( now_epoch - now_epoch % 86400 ))
  next_epoch=$(( base + ((now_epoch - base) / interval_seconds + 1) * interval_seconds ))
  first="$(date -u -d "@$next_epoch" '+%Y-%m-%d %H:%M:%S UTC')"
fi

ctx_arg=""
[ -z "$context" ] || ctx_arg="--context $(printf %q "$context") "

[ -z "$context" ] || echo "Context:   $context"
cat <<EOF

Scheduled: $namespace/$name
Command:   $command
Every:     $every (${interval_seconds}s), first trigger $first
Follow:    oc ${ctx_arg}logs -f deployment/$name -n $namespace
Fetch:     ./deploy.sh ${admin_arg}-c <cluster> -F scheduled_<run-id>
Stop:      oc ${ctx_arg}delete deployment $name -n $namespace
EOF
