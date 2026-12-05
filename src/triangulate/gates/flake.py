"""Phase 7: K-rerun Harbor flake verification gate."""

from __future__ import annotations

from pathlib import Path

from triangulate.schemas import GateResult


def run_flake_gate(task_dir: Path, candidate_id: str, k_reruns: int = 3) -> GateResult:
    """Run K Harbor oracle/nop reruns and require 0 flakes."""
    raise NotImplementedError("Phase 7 (run_flake_gate) is not implemented yet.")
