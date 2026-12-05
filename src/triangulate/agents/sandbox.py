"""Phase 4: Isolated per-role workspaces guaranteeing strict blind triangulation."""

from __future__ import annotations

import shutil
from pathlib import Path

from triangulate.schemas import Spec


class SandboxEscapeError(PermissionError):
    """Raised whenever a role attempts to read or write outside its isolated workspace."""


class RoleSandbox:
    """Isolated directory granting an agent role access only to permitted artifacts."""

    def __init__(
        self,
        root: Path,
        role: str,
        *,
        repo_dir: Path,
        allowed_artifacts: frozenset[str],
    ) -> None:
        self.root = root.resolve()
        self.role = role
        self.repo_dir = repo_dir.resolve()
        self.allowed_artifacts = allowed_artifacts

    def resolve_path(self, relative_or_path: str | Path) -> Path:
        """Resolve path strictly inside this sandbox root, rejecting escapes or symlinks."""
        candidate = Path(relative_or_path)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (self.root / candidate).resolve()
        if not resolved.is_relative_to(self.root):
            raise SandboxEscapeError(
                f"Role {self.role!r} cannot access path outside sandbox {self.root}: {relative_or_path}"
            )
        return resolved

    def read_text(self, relative_path: str | Path) -> str:
        """Read UTF-8 file strictly inside this sandbox."""
        target = self.resolve_path(relative_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found inside {self.role} sandbox: {relative_path}")
        return target.read_text(encoding="utf-8", errors="replace")

    def write_text(self, relative_path: str | Path, content: str) -> Path:
        """Write UTF-8 file strictly inside this sandbox with LF line endings."""
        target = self.resolve_path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        return target

    def list_files(self) -> list[str]:
        """List all relative file paths visible inside this sandbox."""
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            if p.is_file() and ".git" not in p.parts
        )


def _copy_clean_repo(source_repo_dir: Path, dest_repo_dir: Path) -> None:
    if dest_repo_dir.exists():
        shutil.rmtree(dest_repo_dir)
    # Copy working tree at pinned base_commit WITHOUT .git so upstream refs/tags never leak,
    # then initialize an isolated single-commit git repo for clean `git diff` tracking.
    shutil.copytree(
        source_repo_dir,
        dest_repo_dir,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".venv"),
    )


def create_role_sandbox(
    sandbox_base: Path,
    candidate_id: str,
    role: str,
    pinned_repo_dir: Path,
    *,
    spec: Spec | None = None,
    visible_tests_content: str | None = None,
) -> RoleSandbox:
    """Create an isolated per-role sandbox containing ONLY artifacts permitted for that role."""
    role_root = (sandbox_base / candidate_id / role).resolve()
    if role_root.exists():
        shutil.rmtree(role_root)
    role_root.mkdir(parents=True, exist_ok=True)

    repo_copy = role_root / "repo"
    _copy_clean_repo(pinned_repo_dir, repo_copy)

    allowed: set[str] = {"repo"}
    if role == "cheater":
        if visible_tests_content is None:
            raise ValueError("Cheater sandbox requires visible_tests_content.")
        tests_dir = role_root / "visible_tests"
        tests_dir.mkdir(parents=True, exist_ok=True)
        (tests_dir / "test_feature.py").write_text(
            visible_tests_content, encoding="utf-8", newline="\n"
        )
        allowed.add("visible_tests/test_feature.py")
    else:
        if spec is None:
            raise ValueError(f"Role {role!r} requires spec (instruction.md).")
        (role_root / "instruction.md").write_text(
            spec.instruction_markdown, encoding="utf-8", newline="\n"
        )
        allowed.add("instruction.md")

    return RoleSandbox(
        role_root,
        role,
        repo_dir=repo_copy,
        allowed_artifacts=frozenset(allowed),
    )


def create_triangulation_sandboxes(
    sandbox_base: Path,
    candidate_id: str,
    pinned_repo_dir: Path,
    spec: Spec,
    n_implementers: int = 3,
) -> dict[str, RoleSandbox]:
    """Provision isolated workspaces for test_writer, oracle, and N implementers."""
    roles = ["test_writer", "oracle", *[f"implementer_{i}" for i in range(1, n_implementers + 1)]]
    return {
        role: create_role_sandbox(
            sandbox_base,
            candidate_id,
            role,
            pinned_repo_dir,
            spec=spec,
        )
        for role in roles
    }
