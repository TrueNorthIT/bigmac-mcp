"""bigmac MCP server — typed Ollama tools + delegated repo exploration.

Runs on the box as a LaunchDaemon (com.bigmac.mcp), streamable HTTP on :8434/mcp.
Clients: Claude Code sessions across the team (plugin-bundled .mcp.json).
"""

import asyncio
import contextlib
import json
import os

from mcp.server.fastmcp import Context, FastMCP

from . import jobs, ollama

mcp = FastMCP(
    "bigmac",
    host=os.environ.get("MCP_HOST", "0.0.0.0"),
    port=int(os.environ.get("MCP_PORT", "8434")),
)


async def _generate_with_progress(ctx: Context, **kwargs) -> dict:
    """Run a generation, emitting progress so long calls never idle-abort."""
    task = asyncio.create_task(ollama.generate(**kwargs))
    try:
        elapsed = 0
        while not task.done():
            await asyncio.wait({task}, timeout=10)
            if not task.done():
                elapsed += 10
                await ctx.report_progress(progress=elapsed)
        return task.result()
    finally:
        # client disconnect / progress error must not leak the GPU generation
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@mcp.tool()
async def ask(
    prompt: str,
    ctx: Context,
    model: str | None = None,
    think: bool = False,
    system: str | None = None,
) -> str:
    """Send a prompt to bigmac's local LLM. Default model is the fast MoE with
    thinking off — set think=true (and expect latency) for hard reasoning."""
    result = await _generate_with_progress(
        ctx, prompt=prompt, model=model, think=think, system=system
    )
    return result["text"]


@mcp.tool()
async def summarize(text: str, ctx: Context, style: str = "concise bullet points") -> str:
    """Summarize text on bigmac's local LLM (no frontier tokens)."""
    result = await _generate_with_progress(
        ctx,
        prompt=f"Summarise the following as {style}. Plain text only.\n\n{text}",
    )
    return result["text"]


@mcp.tool()
async def classify(items: list[str], labels: list[str], ctx: Context) -> list[dict]:
    """Classify each item into exactly one label using bigmac's local LLM.
    Returns [{item, label}] in input order."""
    numbered = "\n".join(f"{i}: {item}" for i, item in enumerate(items))
    result = await _generate_with_progress(
        ctx,
        prompt=(
            f"Classify each numbered item into exactly one of these labels: "
            f"{json.dumps(labels)}.\nRespond with ONLY a JSON array of label "
            f"strings, one per item, in order.\n\n{numbered}"
        ),
    )
    text = result["text"].strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError(f"model returned no JSON array: {text[:200]}")
    assigned = json.loads(text[start : end + 1])
    if len(assigned) != len(items):
        raise ValueError(f"expected {len(items)} labels, got {len(assigned)}")
    return [{"item": item, "label": label} for item, label in zip(items, assigned)]


@mcp.tool()
async def models() -> dict:
    """Live model inventory and Ollama version on bigmac."""
    return {
        "ollama_version": await ollama.version(),
        "models": [
            {
                "name": m["name"],
                "capabilities": m.get("capabilities", []),
                "size_gb": round(m.get("size", 0) / 1e9, 1),
            }
            for m in await ollama.tags(force=True)
        ],
        "default_preference": ollama.PREFERENCE,
    }


@mcp.tool()
async def usage() -> dict:
    """Token accounting since daemon start: per-model calls and in/out tokens
    handled locally (i.e. kept off the user's Claude budget)."""
    return {"per_model": ollama.usage}


@mcp.tool()
async def explore_start(
    workspace: str, question: str, model: str | None = None, think: bool = False
) -> dict:
    """Start a delegated read-only exploration of a synced workspace. The local
    model runs its own bounded read/grep loop on the box (OpenCode headless).
    Set think=true for hard architectural questions (reasoning enabled — slower,
    deeper). Returns a job id — poll explore_status, then explore_result. Sync the
    repo first with bigmac-sync."""
    job = jobs.start(workspace, question, model, think)
    return {"job_id": job["id"], "state": job["state"]}


@mcp.tool()
async def explore_status(job_id: str) -> dict:
    """State of a delegated exploration job (queued/running/done/failed)."""
    job = jobs.load(job_id)
    return {
        k: job.get(k)
        for k in ("id", "workspace", "state", "created_at", "started_at", "finished_at", "error")
    }


@mcp.tool()
async def explore_result(job_id: str) -> str:
    """Result of a completed exploration job (synthesis with file citations).
    Verify citations against the real repo before relying on them."""
    job = jobs.load(job_id)
    if job["state"] != "done":
        raise ValueError(f"job {job_id} is {job['state']}" + (f": {job.get('error')}" if job.get("error") else ""))
    return job["result"]


@mcp.tool()
async def workspaces() -> list[dict]:
    """Synced workspaces on the box (name, synced_at, file count)."""
    return jobs.list_workspaces()


def main() -> None:
    jobs.startup_recovery()
    jobs.purge_stale_workspaces()
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
