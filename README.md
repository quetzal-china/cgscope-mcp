# cgscope-mcp

[简体中文](README.zh-CN.md)

A worker can show `memory.max = max` and still hit a 512 MiB ceiling. The limit may be one directory up. We saw this with a pair of user systemd units on Debian WSL. gVisor reported the same problem in a Kubernetes pod. [gVisor issue #9580](https://github.com/gvisor/gvisor/issues/9580)

Give cgscope a Linux PID. It walks the visible cgroup v2 hierarchy and shows where that task gets its CPU and memory limits. It works as a CLI or as one read-only tool in an MCP client. The source checkout also [traces task limits](#why-can-fork-fail-at-14-tasks).

## Try the CLI

On Linux or in WSL, try the released CLI against your shell, or replace `$$` with a running worker's PID. This needs uv and Python 3.11+.

```sh
uvx --from https://github.com/quetzal-china/cgscope-mcp/releases/download/v0.1.0/cgscope_mcp-0.1.0-py3-none-any.whl cgscope --pid "$$"
```

From a checkout, use the project's locked dependencies:

```sh
uv sync --locked
uv run cgscope
uv run cgscope --pid "$$"
uv run cgscope --pid "$$" --json
```

Use a PID as numbered in the server's procfs. You can pass the PID of a running build worker or service visible to your user. Omitting it inspects the CLI or MCP server process itself. In a threaded cgroup, different threads of a process can have different CPU limits. A query describes the task at that PID or TID. The CLI returns exit status 1 when it cannot inspect the target, and 2 for invalid arguments.

If you tried it during a slow or failed job, [tell us whether it changed your next step](https://github.com/quetzal-china/cgscope-mcp/issues/1). A case where the build log already had the answer is useful too.

## Why can fork fail at 1/4 tasks?

One worker used just one of four task slots. When a sibling added a thread, the worker's next `fork()` failed with `EAGAIN`. Raising the worker's cap would have left the parent full.

| Cgroup | `pids.current` | `pids.max` | Observed margin |
|---|---:|---:|---:|
| Worker | 1 | 4 | 3 |
| Parent including siblings | 8 | 8 | 0 |

From a checkout that includes this section, try `uv run --locked cgscope --pid "$$" --json` to inspect your shell. Replace `$$` with the worker's Linux PID and run the command outside the affected group if possible.

The v0.1.0 wheel used in the CLI and MCP examples doesn't return `pids`. To get these fields in `inspect_cgroup_limits`, launch the server with `uv run --locked --directory /path/to/cgscope-mcp cgscope-mcp`, using the absolute path to that checkout.

- `pids.value` is 4. Its `source` is the worker's `pids.max`.
- `pids.remaining` is 0. Its `remaining_source` is the parent's `pids.max`. Check sibling workloads there. Each finite cap in `evidence` has a `current` entry with the matching count, path and read status.

Threads count as tasks, including the observer if it shares the group. At each finite limit, cgscope subtracts usage at that level and clamps negative results to zero. It keeps the smallest observed margin, preferring the closest group on ties.

Check `pids.status` before interpreting the margin. With a missing count or hidden ancestor, a `partial` result uses only complete pairs. The margin can even exceed the smallest known cap if that cap's usage was unreadable. A null margin means there was no usable pair. An unavailable PID controller can make the overall report partial while CPU and memory remain fully readable.

Reads happen at different times, and even a positive margin can't guarantee a fork. In a separate test, lowering just the worker's `RLIMIT_NPROC` produced the same error with three slots left. [Kernel PID controller](https://docs.kernel.org/admin-guide/cgroup-v2.html#pid) · [Other causes of EAGAIN](https://man7.org/linux/man-pages/man2/fork.2.html)

## Connect an MCP client

For a client running on Linux, add this stdio server to the client's configuration. It runs the released wheel. If the client cannot find `uvx`, use the absolute path printed by `command -v uvx`.

```json
{
  "mcpServers": {
    "cgscope": {
      "command": "uvx",
      "args": [
        "--from",
        "https://github.com/quetzal-china/cgscope-mcp/releases/download/v0.1.0/cgscope_mcp-0.1.0-py3-none-any.whl",
        "cgscope-mcp"
      ]
    }
  }
}
```

For a Windows client inspecting tasks in WSL, launch the server inside the target distribution. Use the [Windows / WSL configuration](README.zh-CN.md#接入桌面上的-mcp-客户端).

If the first connection times out while uv downloads the wheel and its dependencies, run the CLI example above in the same Linux account first. In Qwen Code, `qwen mcp list` shows `cgscope` as `Connected` after a successful handshake.

Reload the client's MCP configuration. To try `inspect_cgroup_limits`, run `echo $$` in a shell alongside the workload and keep it open. Ask “Which visible cgroup limits PID 1234's memory? Show me the file that sets it,” substituting the PID you just printed. For a real incident, use the running worker's Linux PID. A call with `{}` inspects the MCP server itself.

## Read the answer

In our Debian check the child service had `memory.max = max`. Its parent slice set `memory.max = 536870912` and `cpu.max = 50000 100000`. A query for the child's PID returned 512 MiB and 0.5 CPU, both attributed to files in the parent slice. The server's own cgroup had neither limit. [Reproduce the check](docs/reproduce.md)

The `memory` record looks like this, with the workload names shortened:

| Field | Example | Meaning |
|---|---|---|
| `status` | `limited` | A finite ceiling was observed in a fully inspected visible hierarchy. |
| `value` | `536870912` | Byte ceiling shared by the processes under the limiting cgroup. |
| `source` | `/sys/fs/cgroup/pod/memory.max` | One level with the tightest observed limit. |
| `evidence` | The leaf, the parent and the hierarchy root | Each entry contains its path, raw kernel text when available, and interpretation. |

CPU bandwidth uses the lowest quota/period ratio found in `cpu.max`. A value of 0.5 means half a CPU's time averaged over the quota periods. Memory uses the smallest finite `memory.max`. Both resources are shared with other tasks in the limiting group. Available memory, cpuset affinity, thread count, pressure and transient throttling are separate measurements. [Linux cgroup v2 documentation](https://docs.kernel.org/admin-guide/cgroup-v2.html)

With an 8-CPU parent and a 2-CPU worker, libuv v1.53.0 reported 8 available CPUs. After the upstream fix it reported 2. cgscope showed which group set the limit in both configurations we tried. [Compare the runtime and kernel readings](docs/reproduce.md#when-a-runtime-reports-eight-cpus-for-a-two-cpu-quota)

`unlimited` means no finite hard cap was observed along a complete hierarchy for that controller. The VM and machine still have finite capacity. `partial` means a hidden or unreadable level could impose a tighter bound. A finite value in a partial result is still a useful upper bound. `unknown` means the resource could not be assessed, and `unavailable` at the report level means no usable hierarchy or target could be inspected.

## Scope and data access

The server reads procfs membership, the observer's mount table, and cgroup v2 controller files. It opens the target's proc directory to keep its identity stable across PID reuse and checks membership again at the end of the sample. Controller files are separate kernel reads. They can change while the report is being assembled.

The server runs with the caller's permissions. A target can fall outside the observer's cgroup namespace or its readable mount. Run the server or CLI closer to the workload when the returned evidence is incomplete. Reports include cgroup directory names which may identify workloads. No network transport, arbitrary file reader, process command lines, or write operation is exposed by the tool.

For ranking cgroups by load, pressure or OOM events, see [cgroup-mcp](https://github.com/joemckenney/cgroup-mcp). For host-level system metrics including the current process's limit, see [CMDOP sys_metrics](https://docs.cmdop.ai/reference/tools/sys_metrics). cgscope focuses on explaining ceilings for a selected PID and showing the ancestor responsible.

## Development

```sh
uv sync --locked
uv run --locked pytest
uv build
```

The tests build small cgroup trees and call the stdio server through the official SDK. A separate [container check](.github/workflows/container.yml) runs the CLI in a private cgroup namespace with a real 512 MiB limit and half a CPU. It compares the report with the container's kernel files and checks that hidden ancestors are reported. On unsupported platforms the tool returns a structured unavailable result.

Licensed under [MIT](LICENSE).
