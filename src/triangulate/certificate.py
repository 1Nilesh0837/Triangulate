"""Phase 7: Machine-checkable Validity Certificate builder and verifier."""

from __future__ import annotations

import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING

from triangulate import __version__
from triangulate.config import TriangulateConfig
from triangulate.schemas import (
    AgreementMatrix,
    Certificate,
    CheaterReport,
    FlakeReport,
    GateResult,
    GateStatus,
    HarborGateResult,
    MutationReport,
    Spec,
    SuiteBuildRecord,
    TwinsReport,
)

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger


class CertificationError(RuntimeError):
    """Raised when a task cannot be certified due to missing or failed gate evidence."""


def require_certifiable_suite(build_record: SuiteBuildRecord) -> None:
    """Refuse certification if the baseline suite did not pass in Docker mode."""
    build_record.ensure_certifiable()


def collect_tool_versions() -> dict[str, str]:
    """Read real installed package and runtime versions."""
    tools: dict[str, str] = {
        "triangulate": __version__,
        "python": platform.python_version(),
    }
    for pkg in ("harbor", "pytest", "hypothesis", "pydantic", "tree-sitter", "coverage"):
        try:
            tools[pkg] = version(pkg)
        except PackageNotFoundError:
            tools[pkg] = "not-installed"
    return tools


def build_certificate(
    *,
    task_id: str,
    config: TriangulateConfig,
    build_record: SuiteBuildRecord,
    novelty_result: GateResult,
    spec: Spec,
    agreement: AgreementMatrix,
    mutation_report: MutationReport,
    twins_report: TwinsReport,
    cheater_report: CheaterReport,
    harbor_result: HarborGateResult,
    flake_report: FlakeReport,
) -> Certificate:
    """Assemble a Validity Certificate strictly from verified real gate results."""
    require_certifiable_suite(build_record)

    if novelty_result.status != GateStatus.PASS:
        raise CertificationError(f"Novelty gate did not pass: {novelty_result.reason}")
    if not agreement.full_agreement:
        raise CertificationError("Blind triangulation did not reach full agreement.")
    if not mutation_report.passed_threshold:
        raise CertificationError(
            f"Mutation kill rate {mutation_report.killed_pct:.1f}% is below threshold."
        )
    if not twins_report.passed:
        raise CertificationError(f"Twin tests failed: {twins_report.reason}")
    if not cheater_report.gate_passed:
        raise CertificationError(f"Cheater probe failed: {cheater_report.reason}")
    if not harbor_result.passed:
        raise CertificationError(f"Harbor gate failed: {harbor_result.reason}")
    if not flake_report.passed:
        raise CertificationError(
            f"Flake gate failed: {flake_report.flakes_observed}/{flake_report.k_reruns}."
        )

    return Certificate(
        task_id=task_id,
        repo=config.repo.name,
        base_commit=config.repo.commit,
        nop=harbor_result.nop_reward,
        oracle=harbor_result.oracle_reward,
        solutions_agree=agreement.implementers_agree,
        mutants_killed_pct=round(mutation_report.killed_pct, 2),
        twin_tests_pass=twins_report.passed,
        cheater_failed=cheater_report.failed_hidden_or_twins,
        flakes=f"{flake_report.flakes_observed}/{flake_report.k_reruns}",
        novelty_verified=True,
        spec_clauses=[c.clause_id for c in spec.clauses],
        tool_versions=collect_tool_versions(),
        models_declared=config.llm.roles.declared_models(),
    )


def write_certificate(
    certificate: Certificate,
    path: Path,
    *,
    build_record: SuiteBuildRecord | None = None,
    run_id: str | None = None,
    candidate_id: str | None = None,
    ledger: RunLedger | None = None,
) -> Path:
    """Serialize Certificate to certificate.json after verifying certifiable Docker provenance."""
    if build_record is not None:
        require_certifiable_suite(build_record)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(certificate.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    if ledger is not None and run_id is not None and candidate_id is not None:
        ledger.record_certificate(run_id, candidate_id, certificate)
    return path
