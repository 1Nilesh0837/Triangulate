"""Phase 4: Blind Test Writer generating clause-cited fail_to_pass tests."""

from __future__ import annotations

from pathlib import Path

from triangulate.llm.client import LLMClient
from triangulate.schemas import Spec


def generate_tests(llm: LLMClient, spec: Spec, workspace: Path) -> Path:
    """Generate clause-traced pytest tests seeing only instruction.md and pinned repo."""
    raise NotImplementedError("Phase 4 (generate_tests) is not implemented yet.")
