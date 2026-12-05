"""Phase 7: Harbor 0.25.x nop (0.0) and oracle (1.0) validation gate."""

from __future__ import annotations

from pathlib import Path

from triangulate.schemas import GateResult


def run_harbor_gate(task_dir: Path, candidate_id: str) -> GateResult:
    """Run Harbor nop and oracle agents on packaged task."""
    raise NotImplementedError("Phase 7 (run_harbor_gate) is not implemented yet.")
