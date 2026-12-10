"""Command-line view of the same evidence returned by the MCP tool."""

import argparse
import json

from .target import inspect_target


def render_report(report: dict) -> str:
    lines = [f"PID {report['target_pid']} | {report['status']} | {report['scope']}"]
    if report["membership"] is not None:
        lines.append(f"Membership: {report['membership']}")
    if report["mount"]:
        lines.append(f"Visible hierarchy: {report['mount']['ancestor_visibility']}")
    for name in ("cpu", "memory"):
        resource = report[name]
        value = resource["value"]
        display = f" ({value} {resource['unit']})" if value is not None else ""
        lines.append(f"{name}: {resource['status']}{display}")
        if resource["source"]:
            lines.append(f"  Tightest visible limit: {resource['source']}")
        for item in resource["evidence"]:
            detail = item["raw"] if item["raw"] is not None else item["status"]
            lines.append(f"  {item['path']} = {detail}")
    lines.extend(f"Note: {note}" for note in report["notes"])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Trace the cgroup v2 CPU and memory ceilings visible for a process.")
    parser.add_argument("--pid", type=int, help="target PID as seen by this Linux process (default: self)")
    parser.add_argument("--json", action="store_true", help="print the full machine-readable evidence")
    args = parser.parse_args()
    try:
        report = inspect_target(args.pid)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, ensure_ascii=True) if args.json else render_report(report))
    if report["status"] == "unavailable":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
