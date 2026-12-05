"""Phase 2: Novelty Gate checking upstream HEAD, tags, and changelog."""

from __future__ import annotations

from triangulate.schemas import Candidate, GateResult


def check_novelty(candidate: Candidate) -> GateResult:
    """Verify candidate feature has not already shipped upstream."""
    raise NotImplementedError("Phase 2 (check_novelty) is not implemented yet.")
