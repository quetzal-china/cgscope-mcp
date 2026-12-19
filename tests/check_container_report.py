"""CLI contract checks for the constrained Docker container in container.yml."""

import json
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path


class ContainerReportTests(unittest.TestCase):
    def cli_report(self, pid, expected_exit):
        cmd = [sys.executable, "-m", "cgscope_mcp.cli", "--pid", str(pid), "--json"]
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, expected_exit, completed.stderr + completed.stdout)
        report = json.loads(completed.stdout)
        self.assertEqual(report["target_pid"], pid)
        return report

    def test_private_namespace_reports_finite_visible_upper_bounds(self):
        report = self.cli_report(pid=1, expected_exit=0)
        self.assertEqual(report["membership"], "/")
        self.assertEqual(report["mount"]["ancestor_visibility"], "subtree")
        self.assertEqual(report["status"], "partial")

        cgroup = Path("/sys/fs/cgroup")
        cpu_raw = (cgroup / "cpu.max").read_text().strip()
        quota, period = map(int, cpu_raw.split())
        self.assertEqual(Fraction(quota, period), Fraction(1, 2))
        memory_raw = (cgroup / "memory.max").read_text().strip()
        self.assertEqual(int(memory_raw), 512 * 1024**2)

        for name, value, unit, raw in (
            ("cpu", 0.5, "cores", cpu_raw),
            ("memory", 512 * 1024**2, "bytes", memory_raw),
            ("pids", 64, "tasks", "64"),
        ):
            with self.subTest(resource=name):
                resource = report[name]
                path = str(cgroup / f"{name}.max")
                self.assertEqual(resource["status"], "partial")
                self.assertEqual(resource["value"], value)
                self.assertEqual(resource["unit"], unit)
                self.assertEqual(resource["source"], path)
                evidence = [item for item in resource["evidence"] if item["path"] == path]
                self.assertEqual(len(evidence), 1)
                self.assertEqual(evidence[0]["status"], "limited")
                self.assertEqual(evidence[0]["raw"], raw)

        pids = report["pids"]
        self.assertEqual(pids["remaining_source"], pids["source"])
        # The CLI was alive when it sampled itself, but has now exited.
        current = pids["evidence"][0]["current"]
        self.assertEqual(current["path"], str(cgroup / "pids.current"))
        self.assertGreaterEqual(int(current["raw"]), 2)
        self.assertEqual(pids["remaining"], 64 - int(current["raw"]))

    def test_missing_pid_has_unknown_limits(self):
        report = self.cli_report(pid=2**31 - 1, expected_exit=1)
        self.assertEqual(report["status"], "unavailable")
        self.assertIsNone(report["mount"])
        for name in ("cpu", "memory", "pids"):
            resource = report[name]
            self.assertEqual(resource["status"], "unknown")
            self.assertIsNone(resource["value"])
            self.assertIsNone(resource["source"])
            self.assertEqual(resource["evidence"], [])


if __name__ == "__main__":
    unittest.main()
