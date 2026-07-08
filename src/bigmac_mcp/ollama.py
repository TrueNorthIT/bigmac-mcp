"""Ollama client: live model resolution, generation, usage accounting."""

import os
import time

import httpx

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# Preference order for the grunt-work default; resolve_model falls through to
# whatever /api/tags actually lists so a repulled tag never breaks callers.
PREFERENCE = [
    "qwen3.6:35b-a3b-nvfp4",
    "qwen3.6:35b-a3b-mxfp8",
    "qwen3.6:27b-mxfp8",
    "qwen3.6:27b-nvfp4",
    "qwen2.5-coder:32b",
]

_TAGS_TTL = 60.0
_tags_cache: dict = {"at": 0.0, "models": []}

# model name -> {"calls": n, "in_tokens": n, "out_tokens": n}
usage: dict[str, dict[str, int]] = {}

client = httpx.AsyncClient(base_url=OLLAMA_URL, timeout=httpx.Timeout(300.0, connect=10.0))


async def tags(force: bool = False) -> list[dict]:
    now = time.monotonic()
    if force or now - _tags_cache["at"] > _TAGS_TTL:
        resp = await client.get("/api/tags")
        resp.raise_for_status()
        _tags_cache["models"] = resp.json().get("models", [])
        _tags_cache["at"] = now
    return _tags_cache["models"]


async def resolve_model(requested: str | None = None) -> dict:
    """Return the tags entry for the requested model, or the best available."""
    models = await tags()
    by_name = {m["name"]: m for m in models}
    if requested:
        if requested in by_name:
            return by_name[requested]
        raise ValueError(
            f"model '{requested}' not installed; available: {sorted(by_name)}"
        )
    for name in PREFERENCE:
        if name in by_name:
            return by_name[name]
    if not models:
        raise RuntimeError("no models installed on Ollama")
    return max(models, key=lambda m: m.get("modified_at", ""))


def _supports_thinking(model_entry: dict) -> bool:
    return "thinking" in (model_entry.get("capabilities") or [])


async def generate(
    prompt: str,
    model: str | None = None,
    think: bool = False,
    system: str | None = None,
    num_predict: int | None = None,
) -> dict:
    entry = await resolve_model(model)
    body: dict = {"model": entry["name"], "prompt": prompt, "stream": False}
    if system:
        body["system"] = system
    if _supports_thinking(entry):
        body["think"] = think
        if think and num_predict is None:
            num_predict = 4000
    if num_predict:
        body["options"] = {"num_predict": num_predict}

    resp = await client.post("/api/generate", json=body)
    resp.raise_for_status()
    data = resp.json()

    stats = usage.setdefault(
        entry["name"], {"calls": 0, "in_tokens": 0, "out_tokens": 0}
    )
    stats["calls"] += 1
    stats["in_tokens"] += data.get("prompt_eval_count", 0)
    stats["out_tokens"] += data.get("eval_count", 0)

    return {
        "text": data.get("response", ""),
        "model": entry["name"],
        "in_tokens": data.get("prompt_eval_count", 0),
        "out_tokens": data.get("eval_count", 0),
    }


async def version() -> str:
    resp = await client.get("/api/version")
    resp.raise_for_status()
    return resp.json().get("version", "unknown")
