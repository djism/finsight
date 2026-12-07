"""
Thin LLM client with record/replay caching.

Why this exists:
- The original pipeline pinned `llama-3.3-70b-versatile`. Groq retired it and
  every run started failing with a 404. The model is now config-driven.
- Evals must be reproducible. Every LLM call is keyed by a hash of
  (model, messages, params) and recorded to a JSONL cache. Re-running the eval
  replays recorded responses, so CI can run the full eval without an API key
  and a prompt change shows up as a cache miss instead of silent drift.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import requests

sys.path.append(str(Path(__file__).resolve().parents[1]))
from config import GROQ_API_KEY, LLM_MODEL

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_CACHE = Path(__file__).resolve().parents[1] / "evals" / "cache" / "llm_cache.jsonl"


class CacheMiss(RuntimeError):
    """Raised in replay-only mode when a prompt has no recorded response."""


class LLMClient:
    def __init__(self, model: str = LLM_MODEL, cache_path: Path = DEFAULT_CACHE,
                 replay_only: bool | None = None):
        self.model = model
        self.cache_path = Path(cache_path)
        if replay_only is None:
            replay_only = os.getenv("FINSIGHT_REPLAY_ONLY", "0") == "1" or not GROQ_API_KEY
        self.replay_only = replay_only
        self._cache: dict[str, str] = {}
        if self.cache_path.exists():
            for line in self.cache_path.read_text().splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self._cache[rec["key"]] = rec["response"]

    def _key(self, messages: list[dict], **params) -> str:
        blob = json.dumps({"model": self.model, "messages": messages, "params": params},
                          sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def chat(self, messages: list[dict], *, max_tokens: int = 1200,
             temperature: float = 0.0, json_mode: bool = False) -> str:
        params = {"max_tokens": max_tokens, "temperature": temperature, "json_mode": json_mode}
        key = self._key(messages, **params)
        if key in self._cache:
            return self._cache[key]
        if self.replay_only:
            raise CacheMiss(f"No recorded response for prompt {key[:12]} (replay-only mode)")

        body = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if self.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = "low"
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        for attempt in range(8):
            try:
                resp = requests.post(GROQ_URL, json=body, timeout=(10, 90),
                                     headers={"Authorization": f"Bearer {GROQ_API_KEY}"})
            except requests.RequestException:
                time.sleep(2 ** attempt)
                continue
            if resp.status_code == 429:
                wait = float(resp.headers.get("retry-after", 2 ** attempt))
                time.sleep(min(max(wait, 1.0), 60))
                continue
            if resp.status_code == 400 and json_mode and "json_validate_failed" in resp.text:
                # Model produced invalid JSON under JSON mode: surface it as raw
                # text so callers exercise their fail-closed path.
                content = resp.json().get("error", {}).get("failed_generation", "") or ""
                break
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"].get("content") or ""
            break
        else:
            raise RuntimeError("LLM rate-limited after retries")

        self._cache[key] = content
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with self.cache_path.open("a") as f:
            f.write(json.dumps({"key": key, "model": self.model, "response": content}) + "\n")
        return content
