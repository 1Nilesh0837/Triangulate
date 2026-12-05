"""Pydantic v2 domain models at every boundary of the Triangulate pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class BehaviourAxis(StrEnum):
    """Feature axes that Scout candidates and diversity selection cover."""

    PARAMETER_TYPE = "parameter_type"
    CROSS_OPTION_RULE = "cross_option_rule"
    PRECEDENCE_CONFIG_DEFAULTS = "precedence_config_defaults"
    HELP_UX = "help_ux"
    SHELL_COMPLETION = "shell_completion"
    GROUP_ALIASES = "group_aliases"


class GateStatus(StrEnum):
    """Outcome of any quality or validity gate."""

    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"
    ERROR = "error"


class Candidate(BaseModel):
    """Candidate feature proposal produced by the Repo Scout."""

    candidate_id: str = Field(..., min_length=1)
    repo: str = Field(..., min_length=1)
    base_commit: str = Field(..., min_length=7, max_length=40)
    title: str = Field(..., min_length=3)
    rationale: str = Field(..., min_length=10)
    extension_points: list[str] = Field(..., min_length=1)
    behaviour_axis: BehaviourAxis
    source_symbols: list[str] = Field(default_factory=list)


class Clause(BaseModel):
    """Single numbered behavioral requirement R1..Rn in instruction.md."""

    clause_id: str = Field(..., pattern=r"^R[1-9]\d*$")
    text: str = Field(..., min_length=5)
    observable_behaviour: str = Field(..., min_length=5)
    error_case: str | None = None


class Spec(BaseModel):
    """Black-box task specification emitted by Spec Writer."""

    spec_id: str = Field(..., min_length=1)
    candidate_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=3)
    summary: str = Field(..., min_length=10)
    clauses: list[Clause] = Field(..., min_length=1)
    out_of_scope: list[str] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)
    instruction_markdown: str = Field(..., min_length=10)

    @field_validator("clauses")
    @classmethod
    def _validate_sequential_clause_ids(cls, clauses: list[Clause]) -> list[Clause]:
        expected = [f"R{i}" for i in range(1, len(clauses) + 1)]
        actual = [clause.clause_id for clause in clauses]
        if actual != expected:
            raise ValueError(
                f"Clauses must be numbered sequentially {expected}; got {actual}."
            )
        return clauses


class GateResult(BaseModel):
    """Structured outcome recorded for every pipeline gate."""

    gate_name: str = Field(..., min_length=1)
    candidate_id: str = Field(..., min_length=1)
    status: GateStatus
    score: float | None = None
    reason: str = Field(..., min_length=1)
    details: dict[str, Any] = Field(default_factory=dict)
    duration_sec: float = Field(default=0.0, ge=0.0)
    timestamp: datetime = Field(default_factory=utc_now)


class SuiteBuildRecord(BaseModel):
    """Baseline repository build and test-suite execution record."""

    run_id: str = Field(..., min_length=1)
    repo_name: str = Field(..., min_length=1)
    base_commit: str = Field(..., min_length=40, max_length=40)
    passed: int = Field(..., ge=0)
    failed: int = Field(..., ge=0)
    skipped: int = Field(..., ge=0)
    xfailed: int = Field(..., ge=0)
    errors: int = Field(default=0, ge=0)
    duration_sec: float = Field(..., ge=0.0)
    python_version: str = Field(..., min_length=1)
    pip_freeze_hash: str = Field(..., min_length=64, max_length=64)
    image_id: str | None = None
    working_tree_clean: bool = True
    is_green: bool
    mode: Literal["docker", "local-dev"] = "docker"
    certifiable: bool = True
    report_path: str | None = None
    log_path: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    def ensure_certifiable(self) -> None:
        """Fail closed if this build record did not run green inside Docker."""
        if self.mode != "docker" or not self.certifiable:
            raise RuntimeError(
                f"SuiteBuildRecord for {self.repo_name}@{self.base_commit[:8]} "
                f"has mode={self.mode!r}, certifiable={self.certifiable}; "
                "certification stages require mode='docker' and certifiable=True."
            )
        if not self.is_green:
            raise RuntimeError(
                f"SuiteBuildRecord for {self.repo_name}@{self.base_commit[:8]} "
                f"is not green (failed={self.failed}, errors={self.errors})."
            )


class FailureCase(BaseModel):
    """Rejected candidate logged for auditability and reporting."""

    candidate_id: str = Field(..., min_length=1)
    stage: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class TaskPackage(BaseModel):
    """Materialized Harbor 0.25.x task directory paths."""

    task_id: str = Field(..., min_length=1)
    candidate_id: str = Field(..., min_length=1)
    repo: str = Field(..., min_length=1)
    base_commit: str = Field(..., min_length=40, max_length=40)
    task_dir: Path
    instruction_path: Path
    task_toml_path: Path
    dockerfile_path: Path
    solve_sh_path: Path
    test_sh_path: Path


class Certificate(BaseModel):
    """Machine-checkable Validity Certificate emitted alongside every shipped task."""

    task_id: str = Field(..., min_length=1)
    repo: str = Field(..., min_length=1)
    base_commit: str = Field(..., min_length=40, max_length=40)
    nop: float
    oracle: float
    solutions_agree: str
    mutants_killed_pct: float = Field(..., ge=0.0, le=100.0)
    twin_tests_pass: bool
    cheater_failed: bool
    flakes: str
    novelty_verified: bool
    spec_clauses: list[str] = Field(..., min_length=1)
    generated_at: datetime = Field(default_factory=utc_now)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    models_declared: dict[str, Any] = Field(default_factory=dict)


class RunRecord(BaseModel):
    """Top-level run metadata persisted in the SQLite ledger."""

    run_id: str = Field(..., min_length=1)
    repo_name: str = Field(..., min_length=1)
    base_commit: str = Field(..., min_length=7, max_length=40)
    n_tasks: int = Field(..., ge=1)
    seed: int
    provider: str = Field(..., min_length=1)
    status: str = Field(..., min_length=1)
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
