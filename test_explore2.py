"""Fresh end-to-end proof with a new question."""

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
                        "Why is sleep disabled on this machine, and what command "
                        "configured it? Cite files."
                    ),
                },
            )
            job = json.loads(res.content[0].text)
            d = {"state": "queued"}
            for _ in range(30):
                await asyncio.sleep(8)
                st = await s.call_tool("explore_status", {"job_id": job["job_id"]})
                d = json.loads(st.content[0].text)
                if d["state"] in ("done", "failed"):
                    break
            print("STATE:", d["state"], d.get("error") or "")
            if d["state"] == "done":
                rr = await s.call_tool("explore_result", {"job_id": job["job_id"]})
                print(rr.content[0].text)


asyncio.run(main())
