<!-- Assisted by Claude Code -->
# Alert adapters

Each test can have an adapter at `tests/<test>.py`. `analyze.py` runs the adapter after a scheduled run and compares the test with the two most recent earlier runs that contain it. The adapter decides the message level for its own metrics. The four levels are failure (needs immediate action), warning (needs attention), info (keep an eye on it) and pass (working as intended). A test with `-` has no adapter and is skipped in the alert report. The findings do not change the run status or `summary.txt`.

| Test | What the adapter checks | Severity |
|---|---|---|
| chunked-prefill | Per node and stress entry, TTFT, TPOT, total and output throughput, request latency | Over 20% drift for TTFT, TPOT and latency, or 15% for throughput, from both previous runs is a warning. A failed step is a failure |
| compliance-admin | Every control in the admin compliance run | A failed control is a failure. Skipped controls are info. A step with no failed controls is a pass |
| compliance-hub | Every control in the hub compliance run | A failed control is a failure. Skipped controls are info. A step with no failed controls is a pass |
| component | Per node, sanity checks (GPU count and model, CPU model and count, memory, NUMA, NVLink width and topology, PCIe width and generation) and ideal configuration (CUDA driver, power limit, persistence mode, kernel, hugepages, CPU frequency governor, idle driver and governor, C-states, transparent hugepages) | A sanity mismatch is a failure. An ideal mismatch is a warning. Skipped checks are info |
| dev-env | - | - |
| finetune-lora | - | - |
| fio | Per node and sweep entry, throughput, IOPS, p50 and p99 latency | Over 20% drift from both previous runs is a warning. A changed rw, block size or job count is info. A failed step is a failure |
| fio-virt | The same measurements through the VM disk | Over 20% drift from both previous runs is a warning. A changed rw, block size or job count is info. A failed step is a failure |
| fips-image | check-payload over each configured image, or over the scanner control builds when no images are configured | A pull failure, a control build failure or a nonzero scan exit on a configured image is a failure. A clean scan is a pass. A control scan exit is not judged |
| guidellm | Per node and load profile, mean and median throughput and latency | Over 15% throughput or 20% latency drift from both previous runs is a warning. A changed sweep command or server image is info. A failed step is a failure |
| inference-extended | - | - |
| inference-perf | Per node and load profile, TTFT, TPOT, total and output throughput, request latency | Over 20% drift for TTFT, TPOT and latency, or 15% for throughput, from both previous runs is a warning. A changed sweep command or server image is info. A failed step is a failure |
| iperf3 | Per ordered node pair and stream count, bandwidth in Gbps | Over 20% drift from both previous runs is a warning. A changed mode is info. A failed step is a failure |
| iperf3-virt | Per node, direction and stream count, bandwidth and the ratio to the same-node pod baseline | Under 80% of the pod baseline is a warning. Over 20% drift from both previous runs is a warning. No same-node baseline is info. A failed step is a failure |
| kserve | - | - |
| llm-d-local | NVLink KV transfer median GB/s against the node's nvlinkP2pBandwidth, plus sweep TTFT, TPOT, throughput and request latency | Below 66% of the configured NVLink ceiling is a failure. Over 10% drift from both previous runs is a warning. A GPU split change is info. The sweep uses 20% for latency and 15% for throughput |
| metrics-isolation | Per namespace, own metrics readable and peer metrics refused on both ports | A failed check is a failure. A step with no failures is a pass |
| negative | Over-requests are refused with a legible reason, and admitted pods delete cleanly | A failed check is a failure. A step with no failures is a pass |
| peer-load-high | Per node and load profile under high neighbor load, TTFT, TPOT, total and output throughput, request latency | Over 20% drift for TTFT, TPOT and latency, or 15% for throughput, from both previous runs is a warning. A failed step is a failure |
| peer-load-low | Per node and load profile under low neighbor load, TTFT, TPOT, total and output throughput, request latency | Over 20% drift for TTFT, TPOT and latency, or 15% for throughput, from both previous runs is a warning. A failed step is a failure |
| ping | Own service reachable, peer service unreachable by short name and FQDN | A failed check is a failure. A step with no failures is a pass |
| platform-check | RBAC permissions, API groups and CRD registration | A failed check is a failure. A step with no failures is a pass |
| platform-check-virt | Virtualization API groups and CRD registration | A failed check is a failure. A step with no failures is a pass |
| rwx | A pod on a different node reads what the writer wrote on the RWX claim | A failed check is a failure. A step with no failures is a pass |
| tls-traffic | Sequential, burst and storm handshakes against a throwaway etcd, and the burst rate | A failed handshake is a failure. Over 20% burst rate drift from both previous runs is a warning. A skipped run is info |
| vm-evictability | A plain pod yields to eviction and the VM's launcher pod is protected | A failed check is a failure. QoS classes, disruption budgets and the refusal text are info |
| vm-memory-overhead | The launcher reserves at least the guest memory at three guest sizes | A failed check is a failure. Over 10% overhead ratio drift from both previous runs is a warning |
| vm-migration | A running VM moves to another node without rebooting | A failed check is a failure. Failed heartbeat reads are a warning. Over 20% migration or pause drift from both previous runs is a warning |
| vm-network | The guest's marker is served and the guest reaches every target it probed | A failed check is a failure. A step with no failures is a pass |
| vm-secondary-ipam | The pool fills, the next claim is refused with a reason, and a freed address is reused | A failed check is a failure. Granted addresses, the refusal point and the refusal reasons are info |
| vm-storage | The marker survives a full stop and start and the guest really reboots | A failed check is a failure. The first boot time is info |
