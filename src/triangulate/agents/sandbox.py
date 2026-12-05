"""Phase 4: Isolated per-role filesystem sandboxes."""

from __future__ import annotations

from pathlib import Path


class RoleSandbox:
    """Isolated working directory granting a role access only to permitted artifacts."""

    def __init__(self, root: Path, role: str) -> None:
        self.root = root
        self.role = role
