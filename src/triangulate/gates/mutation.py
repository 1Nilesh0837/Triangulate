"""Phase 6: Mutation testing gate on the oracle diff."""

from __future__ import annotations

from triangulate.schemas import GateResult


def run_mutation_gate(candidate_id: str) -> GateResult:
    """Mutate oracle diff and verify >=90% mutants killed."""
    raise NotImplementedError("Phase 6 (run_mutation_gate) is not implemented yet.")
