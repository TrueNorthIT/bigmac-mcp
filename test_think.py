"""Compare explore with reasoning off vs on. Usage: uv run python test_think.py <workspace>"""

import asyncio
import json
import sys
import time

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

Q = "What are the main components of this project and how do they fit together? Give an architectural overview."


async def run(s, workspace, think):
    t0 = time.monotonic()
    res = await s.call_tool(
        "explore_start", {"workspace": workspace, "question": Q, "think": think}
    )
    jid = json.loads(res.content[0].text)["job_id"]
    while True:
        await asyncio.sleep(8)
        d = json.loads((await s.call_tool("explore_status", {"job_id": jid})).content[0].text)
        if d["state"] in ("done", "failed"):
            break
    secs = round(time.monotonic() - t0)
    label = "THINK=ON " if think else "THINK=OFF"
    if d["state"] != "done":
        print(f"[{label}] {d['state']}: {d.get('error')}")
        return
    ans = (await s.call_tool("explore_result", {"job_id": jid})).content[0].text
    print(f"\n===== {label} · {secs}s =====\n{ans[:900]}")


async def main():
    workspace = sys.argv[1]
    async with streamablehttp_client("http://localhost:8434/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            await run(s, workspace, False)
            await run(s, workspace, True)


asyncio.run(main())
