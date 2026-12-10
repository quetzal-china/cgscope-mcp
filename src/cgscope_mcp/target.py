"""Select a process visible in the observer's procfs and cgroup namespace."""

import os
import sys
from pathlib import Path

from .limits import _empty, _inspect, inspect_limits


def inspect_target(pid: int | None = None) -> dict:
    """Inspect one visible PID. An open proc directory pins its process identity."""
    if pid is not None and (type(pid) is not int or not 1 <= pid <= 2**31 - 1):
        raise ValueError("pid must be a positive 32-bit process ID")
    target_pid = pid
    if pid is None:
        if sys.platform == "linux":
            try:
                target_pid = int(os.readlink("/proc/self"))
            except (OSError, ValueError):
                target_pid = None
        else:
            target_pid = os.getpid()
    if pid is None or sys.platform != "linux":
        report = inspect_limits()
    else:
        try:
            fd = os.open(f"/proc/{pid}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            report = _empty()
            report["notes"].append("The target process is absent or its proc directory is inaccessible.")
        else:
            try:
                # The fd still refers to this task if it exits and the PID is reused.
                membership = Path(f"/proc/self/fd/{fd}/cgroup")
                report = _inspect(Path("/"), live=True, membership_file=membership)
            finally:
                os.close(fd)
    report["target_pid"] = target_pid
    return report
