import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cgscope_mcp.limits import _inspect, _read_proc, inspect_limits


class PlatformTests(unittest.TestCase):
    def test_non_linux_returns_structured_unavailability(self):
        with patch("cgscope_mcp.limits.sys.platform", "win32"):
            result = inspect_limits()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cpu"]["status"], "unknown")


@unittest.skipUnless(os.name == "posix", "fixtures use POSIX directory descriptors")
class HierarchyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.proc = self.root / "proc/self"
        self.proc.mkdir(parents=True)
        self.mount = self.root / "sys/fs/cgroup"
        self.group = self.mount / "team/job"
        self.group.mkdir(parents=True)
        self.membership("0::/team/job")
        self.mounts(["12 1 0:25 / /sys/fs/cgroup rw shared:1 - cgroup2 none rw"])
        for level in (self.mount, self.group.parent, self.group):
            (level / "cgroup.controllers").write_text("cpu memory\n")
        for level in (self.group.parent, self.group):
            (level / "cgroup.type").write_text("domain\n")
            (level / "cpu.max").write_text("max 100000\n")
            (level / "memory.max").write_text("max\n")

    def membership(self, content):
        (self.proc / "cgroup").write_text(content + "\n")

    def mounts(self, lines):
        (self.proc / "mountinfo").write_text("\n".join(lines) + "\n")

    def test_tightest_limits_can_come_from_different_levels_and_periods(self):
        (self.group / "cpu.max").write_text("50000 100000\n")
        (self.group.parent / "cpu.max").write_text("4000 10000\n")
        (self.group / "memory.max").write_text("4096")
        (self.group.parent / "memory.max").write_text("8192")
        result = _inspect(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["cpu"]["status"], "limited")
        self.assertEqual(result["cpu"]["value"], 0.4)
        self.assertEqual(result["cpu"]["source"], "/sys/fs/cgroup/team/cpu.max")
        self.assertEqual(result["memory"]["value"], 4096)
        self.assertEqual(result["memory"]["source"], "/sys/fs/cgroup/team/job/memory.max")
        self.assertEqual([e["raw"] for e in result["cpu"]["evidence"]],
                         ["50000 100000", "4000 10000", None])

    def test_unlimited_nonroot_and_natural_root_absence(self):
        result = _inspect(self.root)
        self.assertEqual(result["mount"]["ancestor_visibility"], "hierarchy_root")
        for name in ("cpu", "memory"):
            self.assertEqual(result[name]["status"], "unlimited")
            self.assertIsNone(result[name]["value"])
            self.assertEqual(result[name]["evidence"][-1]["status"], "hierarchy_root")

    def test_namespace_root_may_hide_tighter_ancestors(self):
        self.mounts(["12 1 0:25 / /sys/fs/cgroup/team rw - cgroup2 none rw"])
        self.membership("0::/job")
        (self.group.parent / "cpu.max").write_text("25000 100000")
        result = _inspect(self.root)
        self.assertEqual(result["mount"]["ancestor_visibility"], "subtree")
        self.assertEqual(result["cpu"]["status"], "partial")
        self.assertEqual(result["cpu"]["value"], 0.25)
        self.assertEqual(result["memory"]["status"], "partial")
        self.assertIsNone(result["memory"]["value"])
        self.assertTrue(result["notes"])

    def test_broad_mount_beats_subtree_bind_mount(self):
        self.mounts(["13 1 0:25 /team/job /sys/fs/cgroup/team/job rw - cgroup2 none rw",
                     "12 1 0:25 / /alias rw - cgroup2 none rw"])
        self.mount.rename(self.root / "alias")
        result = _inspect(self.root)
        self.assertEqual(result["mount"]["mount_point"], "/alias")
        self.assertEqual(result["status"], "ok")

    def test_subtree_mount_root_mapping_and_escaped_mountpoint(self):
        point = self.root / "cgroup space"
        self.group.parent.rename(point)
        self.mounts([r"12 1 0:25 /team /cgroup\040space rw - cgroup2 none rw"])
        (point / "memory.max").write_text("4096")
        result = _inspect(self.root)
        self.assertEqual(result["mount"]["root"], "/team")
        self.assertEqual(result["memory"]["source"], "/cgroup space/memory.max")
        self.assertEqual(result["memory"]["status"], "partial")
        self.assertEqual(len(result["cpu"]["evidence"]), 2)

    def test_partial_for_malformed_limit_retains_known_bound_without_echoing_content(self):
        (self.group / "cpu.max").write_text("unexpected")
        (self.group.parent / "cpu.max").write_text("50000 100000")
        result = _inspect(self.root)
        self.assertEqual(result["cpu"]["value"], 0.5)
        self.assertEqual(result["cpu"]["status"], "partial")
        self.assertEqual(result["cpu"]["evidence"][0]["status"], "invalid")
        self.assertIsNone(result["cpu"]["evidence"][0]["raw"])
        self.assertEqual(result["memory"]["status"], "unlimited")

    def test_disabled_controller_inherits_parent_limit(self):
        (self.group / "memory.max").unlink()
        (self.group / "cgroup.controllers").write_text("cpu")
        (self.group.parent / "memory.max").write_text("4096")
        result = _inspect(self.root)
        self.assertEqual(result["memory"]["evidence"][0]["status"], "controller_inactive")
        self.assertEqual(result["memory"]["status"], "limited")
        self.assertEqual(result["memory"]["value"], 4096)

    def test_zero_is_a_valid_memory_limit(self):
        (self.group / "memory.max").write_text("0")
        result = _inspect(self.root)
        self.assertEqual(result["memory"]["status"], "limited")
        self.assertEqual(result["memory"]["value"], 0)

    def test_controller_absent_from_the_v2_hierarchy_is_unknown(self):
        for level in (self.group, self.group.parent, self.mount):
            (level / "cgroup.controllers").write_text("cpu")
            (level / "memory.max").unlink(missing_ok=True)
        result = _inspect(self.root)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["memory"]["status"], "unknown")
        self.assertEqual(result["memory"]["evidence"][-1]["status"], "controller_unavailable")

    def test_v1_unmatched_and_escaping_memberships(self):
        for content in ("3:memory:/team/job", "0::/../unrelated", "0::/x\nwrong",
                        "0::/team/job\n0::/other"):
            with self.subTest(content=content):
                self.membership(content)
                self.assertEqual(_inspect(self.root)["status"], "unavailable")
        self.membership("0::/team-mate")
        self.mounts(["12 1 0:25 /team /group rw - cgroup2 none rw"])
        self.assertEqual(_inspect(self.root)["status"], "unavailable")

    def test_overmounted_file_and_symlink_are_not_read(self):
        target = self.group / "memory.max"
        (self.root / "other").write_text("1234")
        target.unlink()
        target.symlink_to(self.root / "other")
        result = _inspect(self.root)
        self.assertIsNone(result["memory"]["value"])
        self.assertEqual(result["memory"]["status"], "partial")
        self.mounts(["12 1 0:25 / /sys/fs/cgroup rw - cgroup2 none rw",
                     "13 12 0:50 / /sys/fs/cgroup/team/job/cpu.max rw - tmpfs none rw"])
        result = _inspect(self.root)
        self.assertEqual(result["cpu"]["evidence"][0]["status"], "covered_mount")

    def test_live_fd_identity_rejects_same_device_replacement_and_inaccessible_id(self):
        device = self.group.stat().st_dev
        self.mounts([f"77 1 {os.major(device)}:{os.minor(device)} / /sys/fs/cgroup rw"
                     " - cgroup2 none rw"])
        leaf = self.group / "cpu.max"
        leaf.write_text("1000 100000")
        leaf_inode = leaf.stat().st_ino
        (self.group.parent / "cpu.max").write_text("50000 100000")

        for expected in ("covered_mount", "mount_unverified"):
            with self.subTest(expected=expected):
                def mount_id(fd):
                    if os.fstat(fd).st_ino != leaf_inode:
                        return 77
                    if expected == "covered_mount":
                        return 78
                    raise PermissionError("fdinfo unavailable")

                with patch("cgscope_mcp.limits._fd_mount_id", side_effect=mount_id):
                    result = _inspect(self.root, live=True)
                self.assertEqual(result["cpu"]["status"], "partial")
                self.assertEqual(result["cpu"]["value"], 0.5)
                self.assertEqual(result["cpu"]["evidence"][0]["status"], expected)
                self.assertIsNone(result["cpu"]["evidence"][0]["raw"])
                self.assertEqual(result["memory"]["status"], "unlimited")

    def test_missing_root_file_needs_verified_parent_mount(self):
        device = self.mount.stat().st_dev
        self.mounts([f"42 1 {os.major(device)}:{os.minor(device)} / /sys/fs/cgroup rw"
                     " - cgroup2 none rw"])
        root_inode = self.mount.stat().st_ino

        def mount_id(fd):
            return 43 if os.fstat(fd).st_ino == root_inode else 42

        with patch("cgscope_mcp.limits._fd_mount_id", side_effect=mount_id):
            result = _inspect(self.root, live=True)
        self.assertEqual(result["mount"]["ancestor_visibility"], "unknown")
        self.assertEqual(result["cpu"]["evidence"][-1]["status"], "covered_mount")
        self.assertEqual(result["cpu"]["status"], "partial")

    def test_membership_change_invalidates_collected_limits(self):
        def migrate(path):
            text = _read_proc(path)
            if path.name == "mountinfo":
                self.membership("0::/elsewhere")
            return text

        with patch("cgscope_mcp.limits._read_proc", side_effect=migrate):
            result = _inspect(self.root)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cpu"]["evidence"], [])
