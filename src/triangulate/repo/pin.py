"""Phase 1: Clone target repo at pinned 40-char SHA, build in Docker, and record green suite."""

from __future__ import annotations

from pathlib import Path

from triangulate.config import TriangulateConfig
from triangulate.schemas import SuiteBuildRecord


def pin_and_build(config: TriangulateConfig, run_id: str, dest_dir: Path) -> SuiteBuildRecord:
    """Clone at full SHA, run baseline tests in Docker, and fail if suite is not green."""
    raise NotImplementedError("Phase 1 (pin_and_build) is not implemented yet.")
