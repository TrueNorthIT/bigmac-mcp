"""Smoke test for the bigmac MCP server (run on the box: uv run python test_client.py)."""

import asyncio

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main() -> None:
    async with streamablehttp_client("http://localhost:8434/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("TOOLS:", sorted(t.name for t in tools.tools))
            res = await s.call_tool("ask", {"prompt": "Reply with the single word: ok"})
            print("ASK:", res.content[0].text.strip())
            res = await s.call_tool(
                "classify",
                {"items": ["fix login bug", "add dark mode", "update docs"],
                 "labels": ["bug", "feature", "docs"]},
            )
            print("CLASSIFY:", res.content[0].text[:200])
            res = await s.call_tool("models", {})
            print("MODELS ok:", "qwen3.6:35b-a3b-nvfp4" in res.content[0].text)
            res = await s.call_tool("usage", {})
            print("USAGE:", res.content[0].text)
            res = await s.call_tool("workspaces", {})
            print("WORKSPACES:", res.content[0].text if res.content else "[] (none synced yet)")


asyncio.run(main())
