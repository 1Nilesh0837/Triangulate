"""Phase 7: K-rerun Harbor flake verification gate."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from triangulate.certificate import require_certifiable_suite
from triangulate.config import TriangulateConfig
from triangulate.gates.harbor_gate import run_harbor_agent
from triangulate.repo.runner import RunnerFn, run_command
from triangulate.schemas import (
    FailureCase,
    FlakeReport,
    GateResult,
    GateStatus,
    SuiteBuildRecord,
)

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger


def run_flake_gate(
    task_dir: Path,
    task_id: str,
    candidate_id: str,
    build_record: SuiteBuildRecord,
    config: TriangulateConfig,
    *,
    k_reruns: int | None = None,
    run_id: str | None = None,
    ledger: RunLedger | None = None,
    runner: RunnerFn = run_command,
) -> tuple[GateResult, FlakeReport]:
    """Run K Harbor oracle reruns and require <= max_flakes (default 0/3)."""
    require_certifiable_suite(build_record)

    k = k_reruns if k_reruns is not None else config.thresholds.flake_reruns
    jobs_dir = config.paths.evidence_dir / task_id / "harbor"
    job_name = f"{task_id}_flake"

    rewards = run_harbor_agent(
        task_dir,
        "oracle",
        jobs_dir,
        job_name,
        n_attempts=k,
        timeout_sec=k * (config.docker.build_timeout_sec + config.docker.verifier_timeout_sec),
        runner=runner,
    )

    flakes = sum(1 for r in rewards if abs(r - config.thresholds.oracle_expected) >= 1e-6)
    passed = len(rewards) == k and flakes <= config.thresholds.max_flakes

    flake_report = FlakeReport(
        task_id=task_id,
        k_reruns=k,
        rewards=rewards,
        flakes_observed=flakes,
        passed=passed,
    )
    msg = f"Flakes {flakes}/{k} (max allowed {config.thresholds.max_flakes})"
    gate_res = GateResult(
        gate_name="flake",
        candidate_id=candidate_id,
        status=GateStatus.PASS if passed else GateStatus.FAIL,
        score=1.0 if passed else 0.0,
        reason=msg,
        details={"flakes": f"{flakes}/{k}", "rewards": rewards},
    )
    if ledger is not None and run_id is not None:
        ledger.record_gate_result(run_id, gate_res)
        if not passed:
            ledger.record_failure_case(
                run_id,
                FailureCase(
                    candidate_id=candidate_id,
                    stage="flake",
                    reason=msg,
                    details=gate_res.details,
                ),
            )
    return gate_res, flake_report
