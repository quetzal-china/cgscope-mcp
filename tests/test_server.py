import asyncio
import json
import os
import sys
from importlib.metadata import version

from mcp import Client, StdioServerParameters


def test_inspect_cgroup_limits_over_stdio():
    async def exercise_client():
        process = StdioServerParameters(
            command=sys.executable, args=["-m", "cgscope_mcp.server"]
        )
        # The first request includes a fresh interpreter and cold SDK imports.
        async with Client(process, read_timeout_seconds=90) as client:
            assert client.server_info.name == "cgscope-mcp"
            assert client.server_info.version == version("cgscope-mcp")
            tools = (await client.list_tools()).tools
            assert [tool.name for tool in tools] == ["inspect_cgroup_limits"]
            tool = tools[0]
            assert set(tool.input_schema["properties"]) == {"pid"}
            assert tool.input_schema["additionalProperties"] is False
            assert "pid" not in tool.input_schema.get("required", [])
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.open_world_hint is False

            for arguments in ({}, {"pid": os.getpid()}):
                result = await client.call_tool(tool.name, arguments)
                assert not result.is_error
                assert isinstance(result.structured_content, dict)
                report = result.structured_content
                assert report["scope"] == "visible_cgroup_v2"
                assert report["status"] in {"ok", "partial", "unavailable"}
                assert report["target_pid"] > 0
                pids = report["pids"]
                assert pids["unit"] == "tasks"
                assert (pids["remaining"] is None) == (pids["remaining_source"] is None)
                if pids["remaining"] is not None:
                    level = next(e for e in pids["evidence"] if e["path"] == pids["remaining_source"])
                    assert pids["remaining"] == max(0, int(level["raw"]) - int(level["current"]["raw"]))
                if "pid" in arguments:
                    assert report["target_pid"] == arguments["pid"]
                else:
                    assert report["target_pid"] != os.getpid()
                assert json.loads(result.content[0].text) == report

            for value in (0, -1, 2**31, True, "1"):
                result = await client.call_tool(tool.name, {"pid": value})
                assert result.is_error

            typo = await client.call_tool(tool.name, {"pdi": os.getpid()})
            assert typo.is_error
            assert "Unexpected argument" in typo.content[0].text

    asyncio.run(exercise_client())
