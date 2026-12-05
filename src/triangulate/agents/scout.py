"""Phase 2: Repo Scout agent proposing candidate feature extensions."""

from __future__ import annotations

from triangulate.llm.client import LLMClient
from triangulate.schemas import Candidate


def propose_candidates(llm: LLMClient, repo_name: str, base_commit: str) -> list[Candidate]:
    """Propose candidate features anchored at real repository extension points."""
    raise NotImplementedError("Phase 2 (propose_candidates) is not implemented yet.")
