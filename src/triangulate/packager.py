"""Phase 7: Harbor 0.25.x task package writer."""

from __future__ import annotations

from pathlib import Path

from triangulate.schemas import Spec, TaskPackage


def package_harbor_task(task_id: str, spec: Spec, out_dir: Path) -> TaskPackage:
    """Write instruction.md, task.toml, environment/, solution/, and tests/."""
    raise NotImplementedError("Phase 7 (package_harbor_task) is not implemented yet.")
