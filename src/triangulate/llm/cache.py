"""Deterministic SHA-256 disk cache for all LLM requests and responses."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from triangulate.schemas import utc_now


class LLMMessage(BaseModel):
    """Single message in an LLM conversation."""

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    """Canonical LLM request payload used for execution and cache hashing."""

    provider: str = Field(..., min_length=1)
    model: str = Field(..., min_length=1)
    role: str = Field(..., min_length=1)
    messages: list[LLMMessage] = Field(..., min_length=1)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=1)
    seed: int | None = None
    response_format: str | None = None

    def cache_key_payload(self) -> dict[str, Any]:
        """Build provider-agnostic canonical dict for cross-provider replay hashing."""
        return {
            "model": self.model,
            "role": self.role,
            "messages": [msg.model_dump() for msg in self.messages],
            "temperature": round(self.temperature, 6),
            "max_tokens": self.max_tokens,
            "seed": self.seed,
            "response_format": self.response_format,
        }


class LLMResponse(BaseModel):
    """Cached or freshly generated LLM completion payload."""

    prompt_hash: str = Field(..., min_length=64, max_length=64)
    provider: str = Field(..., min_length=1)
    model: str = Field(..., min_length=1)
    role: str = Field(..., min_length=1)
    content: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached: bool = False
    created_at: datetime = Field(default_factory=utc_now)


@dataclass
class CacheStats:
    """In-memory counters for disk LLM cache activity."""

    hits: int = 0
    misses: int = 0
    writes: int = 0


def compute_prompt_hash(request: LLMRequest) -> str:
    """Compute a deterministic SHA-256 hex digest for an LLMRequest."""
    canonical_json = json.dumps(
        request.cache_key_payload(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


class DiskLLMCache:
    """Atomic JSON file cache on disk keyed by canonical prompt SHA-256."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.stats = CacheStats()

    def entry_path(self, prompt_hash: str) -> Path:
        """Return disk path for a prompt hash."""
        return self.cache_dir / f"{prompt_hash}.json"

    def has(self, prompt_hash: str) -> bool:
        """Return True if a valid cached entry exists for prompt_hash."""
        return self.entry_path(prompt_hash).is_file()

    def get(self, request: LLMRequest) -> LLMResponse | None:
        """Look up a cached response for request, returning None on miss."""
        prompt_hash = compute_prompt_hash(request)
        path = self.entry_path(prompt_hash)
        if not path.is_file():
            self.stats.misses += 1
            return None

        raw = json.loads(path.read_text(encoding="utf-8"))
        response_data = raw.get("response", raw)
        response = LLMResponse.model_validate(response_data)
        self.stats.hits += 1
        return response.model_copy(update={"cached": True})

    def put(self, request: LLMRequest, response: LLMResponse) -> Path:
        """Atomically persist request and response to disk keyed by prompt hash."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        prompt_hash = compute_prompt_hash(request)
        target = self.entry_path(prompt_hash)
        envelope = {
            "prompt_hash": prompt_hash,
            "request": request.model_dump(mode="json"),
            "response": response.model_copy(
                update={"prompt_hash": prompt_hash, "cached": False}
            ).model_dump(mode="json"),
        }
        payload = json.dumps(envelope, indent=2, sort_keys=True)

        fd, tmp_name = tempfile.mkstemp(
            dir=self.cache_dir,
            prefix=f".{prompt_hash[:12]}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        self.stats.writes += 1
        return target

    def clear(self) -> int:
        """Delete all cached JSON entries and return count removed."""
        if not self.cache_dir.exists():
            return 0
        removed = 0
        for path in self.cache_dir.glob("*.json"):
            path.unlink()
            removed += 1
        return removed
