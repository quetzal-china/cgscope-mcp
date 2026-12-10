# Contributing to cgscope

If cgscope picks the wrong limit, the most useful detail is the level where its answer stops matching the kernel files. For example, a report that says “unlimited” when the leaf says `max` and its parent says `536870912` is enough to start a test. You can rename a workload to `pod/app` throughout the example. Keep only the few lines that explain the discrepancy.

Small fixes can go straight to a pull request. For a new controller or a change to the MCP response, open an issue with a sample question and the answer you would expect. That gives us something concrete to design around.

## Run the tests

Use Linux or WSL with Python 3.11+ and uv. From the repository root, run

```sh
uv sync --locked
uv run --locked pytest
```

For a hierarchy bug, add the smallest failing case to `tests/test_limits.py`. Those tests build temporary cgroup trees and run as a normal user. `tests/test_target.py` covers PID selection. `tests/test_server.py` starts the real stdio server through an MCP client.

When changing a dependency, update `pyproject.toml`, run `uv lock`, and include the `uv.lock` change. For packaging changes, also run `uv build`. In the PR, include the test command and result. GitHub Actions runs the tests on Linux when the PR opens.
