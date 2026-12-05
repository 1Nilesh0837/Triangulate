"""Phase 4: Diversified blind Implementers and Oracle solution builder."""

from __future__ import annotations

from pathlib import Path

from triangulate.llm.client import LLMClient
from triangulate.schemas import Spec


def generate_implementation(
    llm: LLMClient, role: str, spec: Spec, workspace: Path
) -> str:
    """Produce a git patch implementing spec from an isolated workspace."""
    raise NotImplementedError("Phase 4 (generate_implementation) is not implemented yet.")
