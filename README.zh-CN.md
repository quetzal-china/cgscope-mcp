# cgscope-mcp

构建任务明明只分到 512 MiB，为什么进程所在目录的 `memory.max` 却写着 `max`？Linux 可以把限额设在上一级。cgscope 从指定任务的 cgroup 往上读，返回最紧的 CPU、内存上限，以及设置它的文件。[gVisor 遇到的实际案例](https://github.com/gvisor/gvisor/issues/9580)

## 先查一个进程

在 Linux 或 Debian WSL 中，有 uv 和 Python 3.11+ 就可以直接试发布版。下面这条命令查当前 shell 的 PID。

```sh
uvx --from https://github.com/quetzal-china/cgscope-mcp/releases/download/v0.1.0/cgscope_mcp-0.1.0-py3-none-any.whl cgscope --pid "$$"
```

需要按仓库锁定的依赖版本运行时，使用本地 checkout。

```sh
git clone https://github.com/quetzal-china/cgscope-mcp.git
cd cgscope-mcp
uv sync --locked
uv run cgscope --pid "$$"
```

把 `$$` 换成构建进程的 Linux PID，就能查该任务。加 `--json` 可保存完整证据。省略 PID 时，结果属于查询工具自身。

如果你在构建变慢或失败时用过它，欢迎记下[这次查询是否改变了你的下一步](https://github.com/quetzal-china/cgscope-mcp/issues/1)。构建日志已经给出答案的例子也有参考价值。

读 CPU 时注意单位：`50000 100000` 表示每 100 毫秒最多使用 50 毫秒 CPU 时间，相当于 0.5 核的带宽。这一层下的任务共享配额。内存字段以字节为单位，`536870912` 对应 512 MiB。

父组给了 8 核带宽、worker 自身只分到 2 核时，我们测到 libuv v1.53.0 报告有 8 核可用，上游修复后返回 2。把父子配额对调，cgscope 仍读到 2 核，指出的限额文件从子组移到了父组。要调整配额时，这个路径能告诉你该查哪一层。[查看实测对照](docs/reproduce.md#when-a-runtime-reports-eight-cpus-for-a-two-cpu-quota)

## 接入桌面上的 MCP 客户端

Windows 客户端可以用 `wsl.exe` 在工作进程所在的发行版启动发布版。先在该发行版的终端运行 `command -v uvx`，将输出的绝对路径填入下面的配置。发行版名称与 `wsl -l -q` 列出的名称一致。

```json
{
  "mcpServers": {
    "cgscope": {
      "command": "wsl.exe",
      "args": [
        "-d", "Debian", "--exec", "/home/me/.local/bin/uvx",
        "--from",
        "https://github.com/quetzal-china/cgscope-mcp/releases/download/v0.1.0/cgscope_mcp-0.1.0-py3-none-any.whl",
        "cgscope-mcp"
      ]
    }
  }
}
```

首次连接需要下载 wheel 和依赖。如果客户端等到超时，先用同一个 WSL 用户运行上面的 CLI 命令，再重新加载客户端配置。在 Qwen Code 中，可以运行 `qwen mcp list` 查看 `cgscope` 是否显示为 `Connected`。

在 WSL 终端运行 `echo $$`，保持终端打开，再用输出的 PID 问客户端：“这个进程的内存上限是多少？给我设置它的文件和值。”平时排查构建任务时，换成 worker 的 Linux PID 即可。[Linux 客户端配置](README.md#connect-an-mcp-client)

## 如何判断结果

| 结果 | 含义 |
|---|---|
| `limited` | 找到有限配额，`source` 给出最紧的来源，`evidence` 列出逐层读数。 |
| `unlimited` | 在完整检查的层级内没有发现该控制器的有限硬上限。机器本身仍有容量限制。 |
| `partial` | 部分祖先不可见或无法读取。如果给了数值，更外层仍可能收紧它。 |
| `unknown` / `unavailable` | 控制器、任务或挂载信息不足，详见 `notes` 和证据。 |

这个工具只读取 Linux cgroup v2。它无法从 WSL 推出 Windows 主机的物理内存，也无法据此直接决定程序该开多少个线程。运行检查不需要 root。

如果 cgscope 报告 `unlimited`，运行时却读到了一个有限的内存预算，可以用 `prlimit --pid <Linux PID> --as --data` 核对进程自身的软限制。我们在同一进程里测到了这种情况：cgroup 没设内存上限，libuv 读到的数据段限制为 96 MiB。[实际对照](docs/reproduce.md#check-a-runtimes-idea-of-available-memory)
