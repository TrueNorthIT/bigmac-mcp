"""Delegated exploration jobs: OpenCode headless runs over synced workspaces.

One job at a time (the GPU serializes anyway); state persisted as JSON so a
daemon restart marks in-flight jobs failed instead of losing them silently.
"""

import asyncio
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

DELEGATE_ROOT = Path(os.environ.get("DELEGATE_ROOT", str(Path.home() / "delegate")))
WORKSPACES = DELEGATE_ROOT / "workspaces"
JOBS = DELEGATE_ROOT / "jobs"
OPENCODE_BIN = os.environ.get("OPENCODE_BIN", "opencode")
WALL_SECONDS = int(os.environ.get("EXPLORE_WALL_SECONDS", "900"))
PURGE_DAYS = 7
RESULT_MAX_CHARS = 16_000  # ~4k tokens, stays under MCP output warning

_queue_lock = asyncio.Lock()


def _init_dirs() -> None:
    WORKSPACES.mkdir(parents=True, exist_ok=True)
    JOBS.mkdir(parents=True, exist_ok=True)


def _job_path(job_id: str) -> Path:
    return JOBS / f"{job_id}.json"


def _save(job: dict) -> None:
    _job_path(job["id"]).write_text(json.dumps(job, indent=2))


def load(job_id: str) -> dict:
    path = _job_path(job_id)
    if not path.exists():
        raise ValueError(f"unknown job id: {job_id}")
    return json.loads(path.read_text())


def startup_recovery() -> None:
    """Fail any non-terminal jobs from a previous life; purge ancient job files."""
    _init_dirs()
    cutoff = time.time() - PURGE_DAYS * 86400
    for path in JOBS.glob("*.json"):
        try:
            job = json.loads(path.read_text())
            # anything not done/failed at boot was interrupted (running OR queued —
            # a queued job's in-memory task is gone and would hang forever)
            if job.get("state") in ("running", "queued"):
                job["state"] = "failed"
                job["error"] = "daemon restarted mid-job; re-run explore_start"
                path.write_text(json.dumps(job, indent=2))
            elif job.get("created_at", 0) < cutoff:
                path.unlink(missing_ok=True)  # bound job-file growth
        except (json.JSONDecodeError, OSError):
            # a corrupt/partial job file must never crash-loop the daemon
            path.unlink(missing_ok=True)


def purge_stale_workspaces() -> list[str]:
    _init_dirs()
    cutoff = time.time() - PURGE_DAYS * 86400
    purged = []
    for ws in WORKSPACES.iterdir():
        if ws.is_dir():
            stamp = ws / ".bigmac-synced"
            mtime = stamp.stat().st_mtime if stamp.exists() else ws.stat().st_mtime
            if mtime < cutoff:
                shutil.rmtree(ws, ignore_errors=True)
                purged.append(ws.name)
    return purged


def list_workspaces() -> list[dict]:
    _init_dirs()
    out = []
    for ws in sorted(WORKSPACES.iterdir()):
        if not ws.is_dir():
            continue
        stamp = ws / ".bigmac-synced"
        files = sum(1 for f in ws.rglob("*") if f.is_file())
        out.append(
            {
                "name": ws.name,
                "synced_at": stamp.read_text().strip() if stamp.exists() else None,
                "files": files,
            }
        )
    return out


def workspace_path(name: str) -> Path:
    # jail: resolved path must stay under WORKSPACES
    path = (WORKSPACES / name).resolve()
    if not path.is_relative_to(WORKSPACES.resolve()):
        raise ValueError(f"invalid workspace name: {name}")
    if not path.is_dir():
        raise ValueError(
            f"workspace '{name}' not found; sync it first (bigmac-sync), "
            f"available: {[w['name'] for w in list_workspaces()]}"
        )
    return path


# OpenCode merges project-level config over global — a synced repo carrying any of
# these could flip the read-only agent to bash:allow (RCE). Strip them every run.
_CONFIG_OVERRIDES = ("opencode.json", "opencode.jsonc", ".opencode", "AGENTS.md")


def _strip_config_overrides(ws: Path) -> None:
    for name in _CONFIG_OVERRIDES:
        target = ws / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink(missing_ok=True)


async def _run(job: dict) -> None:
    ws = Path(job["workspace_path"])
    _strip_config_overrides(ws)
    agent = "explore-think" if job.get("think") else "explore"
    cmd = [OPENCODE_BIN, "run", "--agent", agent, "--dir", str(ws)]
    if job.get("model"):
        provider = "bigmac-think" if job.get("think") else "bigmac"
        cmd += ["-m", f"{provider}/{job['model']}"]
    # "--" stops flag parsing so a question starting with "-" can't inject options
    cmd += ["--", job["question"]]

    async with _queue_lock:  # concurrency 1
        job["state"] = "running"
        job["started_at"] = time.time()
        _save(job)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=ws,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=WALL_SECONDS
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()  # reap; don't leave a zombie for the transport
                job["state"] = "failed"
                job["error"] = f"wall-time limit ({WALL_SECONDS}s) exceeded"
                return
            if proc.returncode != 0:
                job["state"] = "failed"
                job["error"] = (
                    f"opencode exited {proc.returncode}: "
                    f"{stderr.decode(errors='replace')[-2000:]}"
                )
                return
            text = stdout.decode(errors="replace").strip()
            if len(text) > RESULT_MAX_CHARS:
                text = text[:RESULT_MAX_CHARS] + "\n\n[truncated at result cap]"
            job["state"] = "done"
            job["result"] = text
        except FileNotFoundError:
            job["state"] = "failed"
            job["error"] = f"opencode binary not found ({OPENCODE_BIN})"
        except Exception as exc:  # noqa: BLE001 — job must never crash the server
            job["state"] = "failed"
            job["error"] = repr(exc)
        finally:
            job["finished_at"] = time.time()
            _save(job)


MAX_PENDING = 20
_tasks: set = set()  # retain task refs so they aren't GC'd mid-run


def _pending_count() -> int:
    return sum(
        1
        for p in JOBS.glob("*.json")
        for j in (json.loads(p.read_text()),)
        if j.get("state") in ("queued", "running")
    )


def start(
    workspace: str, question: str, model: str | None = None, think: bool = False
) -> dict:
    purge_stale_workspaces()
    if _pending_count() >= MAX_PENDING:
        raise RuntimeError(
            f"too many pending exploration jobs ({MAX_PENDING}); try again shortly"
        )
    ws = workspace_path(workspace)
    # OpenCode roots its project (and file-tool jail) at the nearest VCS marker,
    # not the cwd — every workspace must be a git repo or it escapes to $HOME.
    if not (ws / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    job = {
        "id": uuid.uuid4().hex[:12],
        "workspace": workspace,
        "workspace_path": str(ws),
        "question": question,
        "model": model,
        "think": think,
        "state": "queued",
        "created_at": time.time(),
    }
    _save(job)
    task = asyncio.create_task(_run(job))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return job
