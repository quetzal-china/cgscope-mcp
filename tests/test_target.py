import os
import subprocess
import sys

import pytest

from cgscope_mcp.cli import render_report
from cgscope_mcp.target import inspect_target


@pytest.mark.parametrize("pid", [-1, 0, True, "1", 2**31])
def test_bad_pid(pid):
    with pytest.raises(ValueError):
        inspect_target(pid)


def test_default_reports_its_own_pid():
    report = inspect_target()
    expected = int(os.readlink("/proc/self")) if sys.platform == "linux" else os.getpid()
    assert report["target_pid"] == expected
    assert f"PID {expected}" in render_report(report)


@pytest.mark.skipif(sys.platform != "linux", reason="requires procfs")
def test_explicit_pid_uses_procfs_numbering_even_if_it_matches_getpid(monkeypatch):
    monkeypatch.setattr(os, "getpid", lambda: 2**31 - 1)
    assert inspect_target(2**31 - 1)["status"] == "unavailable"
    assert inspect_target()["target_pid"] == int(os.readlink("/proc/self"))


@pytest.mark.skipif(sys.platform != "linux", reason="requires procfs")
def test_child_process_shares_membership_and_an_exited_child_is_unavailable():
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as child:
        try:
            own = inspect_target()
            target = inspect_target(child.pid)
            assert target["target_pid"] == child.pid
            assert target["membership"] == own["membership"]
            assert (target["cpu"], target["memory"]) == (own["cpu"], own["memory"])
        finally:
            child.terminate()
    assert inspect_target(child.pid)["status"] == "unavailable"
