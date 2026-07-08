"""Run a delegation job: uv run python run_explore.py <workspace> "<question>" """

import asyncio
import json
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main() -> None:
    workspace, question = sys.argv[1], sys.argv[2]
    async with streamablehttp_client("http://localhost:8434/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(
                "explore_start", {"workspace": workspace, "question": question}
            )
            job = json.loads(res.content[0].text)
            d = {"state": "queued"}
            for _ in range(70):
                await asyncio.sleep(10)
                st = await s.call_tool("explore_status", {"job_id": job["job_id"]})
                d = json.loads(st.content[0].text)
                if d["state"] in ("done", "failed"):
                    break
            print("STATE:", d["state"], d.get("error") or "")
            if d["state"] == "done":
                rr = await s.call_tool("explore_result", {"job_id": job["job_id"]})
                print(rr.content[0].text)


asyncio.run(main())
