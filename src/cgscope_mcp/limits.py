"""Inspect CPU bandwidth, memory and task limits along the visible cgroup v2 hierarchy."""

from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path, PurePosixPath

_PROC_LIMIT = 4 * 1024 * 1024
_MAX_LEVELS = 128
_UNITS = {"cpu": "cores", "memory": "bytes", "pids": "tasks"}
_ESCAPES = {r"\040": " ", r"\011": "\t", r"\012": "\n", r"\134": "\\"}


@dataclass(frozen=True)
class _Mount:
    root: PurePosixPath
    point: PurePosixPath
    device: tuple[int, int]
    mount_id: int


def _absolute(text: str) -> PurePosixPath:
    if not text.startswith("/") or text.startswith("//") or "\0" in text:
        raise ValueError("invalid absolute path")
    if any(component in (".", "..") for component in text.split("/")):
        raise ValueError("relative path component")
    return PurePosixPath(text)


def _unescape(field: str) -> str:
    return re.sub(r"\\(?:040|011|012|134)", lambda m: _ESCAPES[m[0]], field)


def _read_proc(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(_PROC_LIMIT + 1)
    if len(data) > _PROC_LIMIT:
        raise ValueError("oversized proc record")
    return data.decode("utf-8")


def _mounts(text: str) -> tuple[list[_Mount], list[PurePosixPath]]:
    candidates = []
    points = []
    for line in text.splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if not separator or len(fields) < 6 or not right.split():
            raise ValueError("incomplete mount record")
        point = _absolute(_unescape(fields[4]))
        points.append(point)
        if right.split()[0] == "cgroup2":
            try:
                root = _absolute(_unescape(fields[3]))
            except ValueError:
                # Inherited mounts can have a root outside the cgroup namespace.
                continue
            major, minor = fields[2].split(":")
            candidates.append(_Mount(root, point, (int(major), int(minor)), int(fields[0])))
    return candidates, points


def _empty_resource(name: str) -> dict:
    result = {"status": "unknown", "value": None, "unit": _UNITS[name], "source": None, "evidence": []}
    if name == "pids":
        result.update(remaining=None, remaining_source=None)
    return result


def _empty() -> dict:
    return {
        "scope": "visible_cgroup_v2",
        "status": "unavailable",
        "membership": None,
        "mount": None,
        **{name: _empty_resource(name) for name in _UNITS},
        "notes": [],
    }


def _fd_mount_id(fd: int) -> int:
    # Regular-file and directory fdinfo include mnt_id on Linux since 3.15.
    with open(f"/proc/self/fdinfo/{fd}", "rb") as stream:
        match = re.search(rb"^mnt_id:[ \t]*([0-9]+)$", stream.read(2048), re.MULTILINE)
    if match is None:
        raise ValueError("mount ID unavailable")
    return int(match[1])


class _View:
    """Read fixed attributes through directory descriptors without following symlinks."""

    def __init__(self, root: Path, mount: _Mount, points: list[PurePosixPath], live: bool):
        self.root = root
        self.mount = mount if live else None
        self.covered = [p for p in points if p != mount.point and p.is_relative_to(mount.point)]
        self.stacked = points.count(mount.point) != 1

    def _mount_error(self, fd: int) -> str | None:
        if self.mount is None:
            return None
        device = os.fstat(fd).st_dev
        if (os.major(device), os.minor(device)) != self.mount.device:
            return "covered_mount"
        try:
            mount_id = _fd_mount_id(fd)
        except (OSError, ValueError):
            return "mount_unverified"
        if mount_id != self.mount.mount_id:
            return "covered_mount"
        return None

    def read(self, path: PurePosixPath) -> tuple[str, str | None]:
        if self.stacked or any(path.is_relative_to(p) for p in self.covered):
            return "covered_mount", None
        directory = os.O_DIRECTORY | getattr(os, "O_PATH", os.O_RDONLY) | os.O_NOFOLLOW
        fd = None
        try:
            fd = os.open(self.root, directory)
            for part in path.parent.parts[1:]:
                child = os.open(part, directory, dir_fd=fd)
                os.close(fd)
                fd = child
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                leaf = os.open(path.name, flags, dir_fd=fd)
            except FileNotFoundError:
                # Root detection also depends on which mount reported absence.
                return self._mount_error(fd) or "missing", None
            try:
                info = os.fstat(leaf)
                if not stat.S_ISREG(info.st_mode):
                    return "invalid_file", None
                error = self._mount_error(leaf)
                if error:
                    return error, None
                data = os.read(leaf, 1025)
                if len(data) > 1024:
                    return "invalid", None
                return "read", data.decode("ascii").strip()
            finally:
                os.close(leaf)
        except FileNotFoundError:
            return "missing", None
        except PermissionError:
            return "permission_denied", None
        except (OSError, UnicodeError):
            return "unreadable", None
        finally:
            if fd is not None:
                os.close(fd)


def _uint(token: str) -> int:
    if not re.fullmatch(r"[0-9]{1,20}", token):
        raise ValueError("invalid kernel integer")
    result = int(token)
    if result >= 2**64:
        raise ValueError("outside kernel integer range")
    return result


def _parse(raw: str, cpu: bool) -> int | Fraction | None:
    if cpu:
        quota, period = raw.split()
        denominator = _uint(period)
        if not denominator:
            raise ValueError("zero period")
        if quota == "max":
            return None
        numerator = _uint(quota)
        if not numerator:
            raise ValueError("zero CPU quota")
        return Fraction(numerator, denominator)
    return None if raw == "max" else _uint(raw)


def _task_count(view: _View, level: PurePosixPath) -> tuple[dict, int | None]:
    path = level / "pids.current"
    status, raw = view.read(path)
    count = None
    if status == "read":
        try:
            count = _uint(raw)
        except ValueError:
            status, raw = "invalid", None
    return {"path": str(path), "status": status, "raw": raw}, count


def _resource(view: _View, levels: list[PurePosixPath], resource: str, *,
              full_root: bool, incomplete: bool) -> dict:
    cpu = resource == "cpu"
    result = _empty_resource(resource)
    best = None
    observed = False
    for level in levels:
        path = level / (resource + ".max")
        bound = None
        status, raw = view.read(path)
        if status == "read":
            try:
                bound = _parse(raw, cpu)
            except ValueError:
                status, raw = "invalid", None
            else:
                observed = True
                status = "unlimited" if bound is None else "limited"
                if bound is not None and (best is None or bound < best):
                    best = bound
                    result["source"] = str(path)
        elif status == "missing":
            controllers, available = view.read(level / "cgroup.controllers")
            if controllers == "read":
                if full_root and level == levels[-1]:
                    if resource in available.split():
                        status = "hierarchy_root"
                        observed = True
                    else:
                        status = "controller_unavailable"
                elif resource not in available.split():
                    status = "controller_inactive"
        if status not in {"limited", "unlimited", "hierarchy_root", "controller_inactive"}:
            incomplete = True
        item = {"path": str(path), "status": status, "raw": raw}
        if resource == "pids" and bound is not None:
            # Ancestors count sibling tasks too. Compare each limit against
            # its own usage, even when the leaf has a smaller static limit.
            item["current"], count = _task_count(view, level)
            if count is None:
                incomplete = True
            else:
                remaining = max(0, bound - count)
                if result["remaining"] is None or remaining < result["remaining"]:
                    result.update(remaining=remaining, remaining_source=str(path))
        result["evidence"].append(item)
    if best is not None:
        result["value"] = float(best) if cpu else best
    if observed:
        result["status"] = "partial" if incomplete else ("unlimited" if best is None else "limited")
    return result


def _inspect(root: Path, *, live: bool = False, membership_file: Path | None = None) -> dict:
    result = _empty()
    proc = root / "proc" / "self"
    if membership_file is None:
        membership_file = proc / "cgroup"
    try:
        membership_text = _read_proc(membership_file)
        lines = membership_text.splitlines()
        if not all(re.match(r"^[0-9]+:[^:]*:/", line) for line in lines):
            raise ValueError("ambiguous membership record")
        records = [line[3:] for line in lines if line.startswith("0::")]
        if len(records) != 1:
            result["notes"].append("No unique cgroup v2 membership was reported.")
            return result
        membership = _absolute(records[0])
        result["membership"] = str(membership)
        mounts, points = _mounts(_read_proc(proc / "mountinfo"))
    except (OSError, ValueError):
        result["notes"].append("The process cgroup or mount record was unreadable or unsupported.")
        return result

    # A broader mount can reveal a tighter ancestor ceiling than a subtree bind mount.
    mounts = sorted((m for m in mounts if membership.is_relative_to(m.root)),
                    key=lambda m: (len(m.root.parts), len(m.point.parts)))
    fallback = None
    for mount in mounts:
        leaf = mount.point / membership.relative_to(mount.root)
        view = _View(root, mount, points, live)
        if view.read(leaf / "cgroup.controllers")[0] == "read":
            break
        if fallback is None and view.read(mount.point / "cgroup.controllers")[0] == "read":
            fallback = mount, leaf, view
    else:
        if fallback is None:
            result["notes"].append("No readable cgroup v2 mount could be matched to the process.")
            return result
        mount, leaf, view = fallback

    root_type, _ = view.read(mount.point / "cgroup.type")
    controllers, _ = view.read(mount.point / "cgroup.controllers")
    full_root = mount.root == PurePosixPath("/") and root_type == "missing" and controllers == "read"
    if full_root:
        visibility = "hierarchy_root"
    elif mount.root != PurePosixPath("/") or root_type == "read":
        visibility = "subtree"
    else:
        visibility = "unknown"
    result["mount"] = {"root": str(mount.root), "mount_point": str(mount.point),
                       "ancestor_visibility": visibility}
    if not full_root:
        result["notes"].append("Ancestors above this mount may impose tighter limits.")

    levels = [leaf]
    while levels[-1] != mount.point and len(levels) < _MAX_LEVELS:
        levels.append(levels[-1].parent)
    truncated = levels[-1] != mount.point
    if truncated:
        result["notes"].append("Ancestor traversal reached the inspection depth limit.")
    for name in _UNITS:
        result[name] = _resource(view, levels, name, full_root=full_root and not truncated,
                                 incomplete=not full_root or truncated)
    result["status"] = "partial" if any(result[n]["status"] in ("unknown", "partial")
                                        for n in _UNITS) else "ok"
    # The kernel may migrate a task while the files are being sampled.
    try:
        stable = _read_proc(membership_file) == membership_text
    except (OSError, ValueError):
        stable = False
    if not stable:
        result = _empty()
        result["notes"].append("Cgroup membership changed or became unreadable during inspection.")
    return result


def inspect_limits() -> dict:
    """Return the server process's visible cgroup v2 ceilings and supporting observations."""
    if sys.platform != "linux":
        result = _empty()
        result["notes"].append("Linux cgroup v2 is required.")
        return result
    return _inspect(Path("/"), live=True)
