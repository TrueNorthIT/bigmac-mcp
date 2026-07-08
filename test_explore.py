"""Tier-3 gate: delegated exploration end-to-end (run on the box)."""

import asyncio
import json

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main() -> None:
    async with streamablehttp_client("http://localhost:8434/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(
                "explore_start",
                {
                    "workspace": "bigmac-docs",
                    "question": (
                        "How is log rotation configured on this box, and which "
                        "config file controls it? Cite the files you used."
                    ),
                },
            )
            job = json.loads(res.content[0].text)
            print("START:", job)
            state = None
            for _ in range(55):
                await asyncio.sleep(10)
                st = await s.call_tool("explore_status", {"job_id": job["job_id"]})
                d = json.loads(st.content[0].text)
                if d["state"] != state:
                    state = d["state"]
                    print("STATUS:", state, d.get("error") or "")
                if state in ("done", "failed"):
                    break
            if state == "done":
                rr = await s.call_tool("explore_result", {"job_id": job["job_id"]})
                print("RESULT:\n" + rr.content[0].text)


asyncio.run(main())
