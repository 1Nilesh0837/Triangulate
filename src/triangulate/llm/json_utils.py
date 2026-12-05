"""Shared JSON payload extraction helper for structured LLM outputs."""

from __future__ import annotations

import json
import re
from typing import Any

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def parse_llm_json(raw_text: str) -> Any:
    """Parse JSON from raw or markdown-fenced LLM output, raising ValueError on failure."""
    stripped = _THINK_BLOCK_RE.sub("", raw_text).strip()
    if not stripped:
        raise ValueError("LLM returned empty response when JSON was expected.")

    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    match = _FENCED_BLOCK_RE.search(stripped)
    if match:
        return json.loads(match.group(1).strip())

    # Fallback: slice from first '{' or '[' to matching end.
    first_obj = stripped.find("{")
    first_arr = stripped.find("[")
    starts = [idx for idx in (first_obj, first_arr) if idx != -1]
    if not starts:
        raise ValueError(f"No JSON object or array found in LLM output: {stripped[:200]!r}")
    start = min(starts)
    end_char = "}" if stripped[start] == "{" else "]"
    end = stripped.rfind(end_char)
    if end <= start:
        raise ValueError(f"Unterminated JSON payload in LLM output: {stripped[:200]!r}")
    return json.loads(stripped[start : end + 1])
