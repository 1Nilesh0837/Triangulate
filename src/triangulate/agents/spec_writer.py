"""Phase 3: Black-box Spec Writer emitting numbered clauses R1..Rn."""

from __future__ import annotations

from triangulate.llm.client import LLMClient
from triangulate.schemas import Candidate, Spec


def write_spec(llm: LLMClient, candidate: Candidate) -> Spec:
    """Produce instruction.md clauses R1..Rn without implementation hints."""
    raise NotImplementedError("Phase 3 (write_spec) is not implemented yet.")
