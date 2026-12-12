# Verify a process limit on Linux

This example runs an idle process with a 512 MiB memory ceiling and a CPU bandwidth quota of 50%. It uses the current user's systemd manager on a cgroup v2 system. Run it from a checkout with Python 3.11+ and uv. On WSL, use a distribution with a working user manager and CPU and memory controllers delegated to it.

```sh
uv sync --locked
(
  set -eu
  unit="cgscope-demo-$(cat /proc/sys/kernel/random/uuid).service"
  systemd-run --user --quiet --collect --unit="$unit" \
    --property=MemoryMax=512M --property=CPUQuota=50% /usr/bin/sleep 60
  trap 'systemctl --user stop "$unit" >/dev/null 2>&1 || true' EXIT
  pid=$(systemctl --user show "$unit" --property=MainPID --value)
  group=$(systemctl --user show "$unit" --property=ControlGroup --value)
  cat "/sys/fs/cgroup$group/cpu.max" "/sys/fs/cgroup$group/memory.max"
  uv run --locked cgscope --pid "$pid" --json
)
```

On Debian WSL2 the two file reads returned `50000 100000` and `536870912`. The JSON reported 0.5 CPUs of bandwidth and 536870912 bytes. Both `source` fields pointed to the files just read. A tighter ancestor on another machine can change the result. The shell stops the unit when it exits, and `--collect` lets systemd unload it. The sleep also exits on its own after 60 seconds.

## When the parent sets the limit

We also tested a user-owned temporary slice with the same two limits. A child service in that slice ran an idle process without setting a CPU quota or memory ceiling of its own. The MCP client passed the child's PID to `inspect_cgroup_limits`. These were the actual kernel reads, with the unit names shortened.

| Kernel file relative to the test slice | Raw value |
|---|---|
| `child.service/cpu.max` | File absent at this level |
| `child.service/memory.max` | `max` |
| `cpu.max` | `50000 100000` |
| `memory.max` | `536870912` |

The tool returned `cpu.value = 0.5` and `memory.value = 536870912`, both with status `limited`. The source paths ended in `parent.slice/cpu.max` and `parent.slice/memory.max`. Reading just the two child files misses both limits. After the test the user manager unloaded the service and slice, and both cgroup directories disappeared.

## When a runtime reports eight CPUs for a two-CPU quota

We reproduced [libuv #5375](https://github.com/libuv/libuv/issues/5375) in two temporary systemd units on Debian WSL2. In each service one process called `uv_available_parallelism()` from three builds of libuv, then inspected its own PID with cgscope v0.1.0. The process could run on 14 logical CPUs. The first two columns give the kernel's raw `cpu.max` values.

| Parent slice | Child service | libuv v1.53.0 | Before fix (`9c2ddf3e`) | After fix (`156e63c9`) | cgscope bandwidth and source |
|---|---|---:|---:|---:|---|
| `800000 100000` | `200000 100000` | 8 | 8 | 2 | 2 CPUs, child service |
| `200000 100000` | `800000 100000` | 2 | 2 | 2 | 2 CPUs, parent slice |

[libuv merged the fix into v1.x](https://github.com/libuv/libuv/pull/5377). To check a deployed Node worker, log `process.versions.uv` and `os.availableParallelism()` in that worker. While it is running, use `cgscope --pid <worker-pid> --json` to find the quota in `cpu.source`. A parent quota is shared with sibling groups. Use `taskset -pc <worker-pid>` to check the thread's affinity. The table records idle probes. Diagnosing slow work also requires measurements under load.

## Check a runtime's idea of available memory

[libuv issue #5392](https://github.com/libuv/libuv/issues/5392) reports a difference between setting a limit on a service and setting it on a parent slice. We compared Debian's libuv 1.50.0 and cgscope v0.1.0 in a process running under each configuration. The libuv column is the raw result of `uv_get_constrained_memory()`.

| Limit placement | Process cgroup's `memory.max` | libuv result (bytes) | cgscope result |
|---|---:|---:|---|
| 256 MiB on the service | 268435456 | 268435456 | 256 MiB, from the service |
| 300 MiB on its parent slice | max | 18446744073709551615 | 300 MiB, from the parent |

If a runtime appears to have the wrong memory budget, run `cgscope --pid <worker-pid> --json` while the worker is alive. Compare the reported `memory.source` with the raw kernel file and with the runtime's own value. This checks the hard ceiling. Free memory, heap size and the cause of a previous process exit each need separate measurements.

There is also a legitimate reason for the two numbers to differ. In a cgroup
with `memory.max = max` throughout the hierarchy, we gave one process a 256 MiB
soft address-space limit and a 96 MiB soft data-segment limit. cgscope still
reported `memory.status = unlimited`. In that same process, libuv v1.x
(`26f0ed0d`) returned 96 MiB from `uv_get_constrained_memory()`.
On Linux, `prlimit --pid <worker-pid> --as --data` shows those two process
limits. Check them before changing the parent cgroup's configuration.
[How libuv reads Unix resource limits](https://github.com/libuv/libuv/blob/26f0ed0d723770a01cb8057a1f01595e65bd21cc/src/unix/core.c#L2185-L2205)
