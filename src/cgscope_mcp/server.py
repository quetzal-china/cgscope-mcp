"""Expose visible process cgroup limits over MCP stdio."""

from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Tool, ToolAnnotations
from pydantic import Field

from .target import inspect_target


class CgroupServer(MCPServer):
    """Reject misspelled arguments before they can select the default process."""

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema["additionalProperties"] = False
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        for tool in await self.list_tools():
            if tool.name == name and arguments.keys() - tool.input_schema["properties"].keys():
                raise ToolError("Unexpected argument. The only accepted argument is pid.")
        return await super().call_tool(name, arguments, context)


try:
    package_version = version("cgscope-mcp")
except PackageNotFoundError:
    package_version = "0+source"

server = CgroupServer("cgscope-mcp", version=package_version)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def inspect_cgroup_limits(
    pid: Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)] | None = None,
) -> dict[str, Any]:
    """Report visible cgroup v2 CPU, memory and task limits for a process.

    Supply a PID or thread ID visible in the server's procfs, or omit it to
    inspect the server itself. Threads in threaded cgroups may have different
    CPU bandwidth limits. For fork failures, compare pids.source (smallest
    cap) with pids.remaining_source (least headroom, including siblings).
    Counts include threads. Positive headroom does not guarantee a fork.
    """
    return inspect_target(pid)


def main() -> None:
    """Start the stdio transport used by MCP clients."""
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
