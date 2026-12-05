"""Phase 7: Harbor 0.25.x nop (0.0) and oracle (1.0) container validation gate."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from triangulate.certificate import require_certifiable_suite
from triangulate.config import TriangulateConfig
from triangulate.logging_utils import get_logger
from triangulate.repo.runner import RunnerFn, docker_available, run_command
from triangulate.schemas import (
    FailureCase,
    GateResult,
    GateStatus,
    HarborGateResult,
    SuiteBuildRecord,
)

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger

logger = get_logger(__name__)


class HarborGateError(RuntimeError):
    """Raised when Harbor execution fails or non-certifiable build mode is passed."""


def extract_trial_rewards(job_dir: Path) -> list[float]:
    """Read real rewards written by Harbor verifier from trial subdirectories."""
    if not job_dir.is_dir():
        raise HarborGateError(f"Harbor job output directory not found: {job_dir}")

    rewards: list[float] = []
    for trial_dir in sorted(p for p in job_dir.iterdir() if p.is_dir()):
        reward_json = trial_dir / "verifier" / "reward.json"
        reward_txt = trial_dir / "verifier" / "reward.txt"
        result_json = trial_dir / "result.json"

        if reward_json.is_file():
            payload = json.loads(reward_json.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and "reward" in payload:
                rewards.append(float(payload["reward"]))
                continue
        if reward_txt.is_file():
            rewards.append(float(reward_txt.read_text(encoding="utf-8").strip()))
            continue
        if result_json.is_file():
            res = json.loads(result_json.read_text(encoding="utf-8"))
            ver_res = res.get("verifier_result") or {}
            rw = ver_res.get("rewards") or {}
            if isinstance(rw, dict) and "reward" in rw:
                rewards.append(float(rw["reward"]))
                continue

    if not rewards:
        raise HarborGateError(f"No Harbor verifier rewards found under {job_dir}")
    return rewards


def run_harbor_agent(
    task_dir: Path,
    agent_name: str,
    jobs_dir: Path,
    job_name: str,
    *,
    n_attempts: int = 1,
    timeout_sec: float = 900.0,
    runner: RunnerFn = run_command,
) -> list[float]:
    """Invoke Harbor 0.25.x CLI (`python -m harbor.cli.main run ...`) and extract real rewards."""
    jobs_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "harbor.cli.main",
        "run",
        "-p",
        str(task_dir.resolve()),
        "-a",
        agent_name,
        "-o",
        str(jobs_dir.resolve()),
        "--job-name",
        job_name,
        "-k",
        str(n_attempts),
        "-y",
        "-q",
    ]
    runner(cmd, timeout_sec=timeout_sec, check=True)
    return extract_trial_rewards(jobs_dir / job_name)


def run_harbor_gate(
    task_dir: Path,
    task_id: str,
    candidate_id: str,
    build_record: SuiteBuildRecord,
    config: TriangulateConfig,
    *,
    run_id: str | None = None,
    ledger: RunLedger | None = None,
    runner: RunnerFn = run_command,
) -> tuple[GateResult, HarborGateResult]:
    """Run Harbor nop (must be 0.0) and oracle (must be 1.0) in Docker mode only."""
    require_certifiable_suite(build_record)

    has_docker, reason = docker_available(runner=runner)
    if not has_docker:
        raise HarborGateError(
            f"Harbor certification requires Docker ({reason}). "
            "Install Docker Desktop (WSL2 backend); local-dev mode cannot certify tasks."
        )

    jobs_dir = config.paths.evidence_dir / task_id / "harbor"
    nop_job = f"{task_id}_nop"
    oracle_job = f"{task_id}_oracle"

    nop_rewards = run_harbor_agent(
        task_dir,
        "nop",
        jobs_dir,
        nop_job,
        n_attempts=1,
        timeout_sec=config.docker.build_timeout_sec + config.docker.verifier_timeout_sec,
        runner=runner,
    )
    oracle_rewards = run_harbor_agent(
        task_dir,
        "oracle",
        jobs_dir,
        oracle_job,
        n_attempts=1,
        timeout_sec=config.docker.build_timeout_sec + config.docker.verifier_timeout_sec,
        runner=runner,
    )

    nop_score = nop_rewards[0]
    oracle_score = oracle_rewards[0]
    passed = (
        abs(nop_score - config.thresholds.nop_expected) < 1e-6
        and abs(oracle_score - config.thresholds.oracle_expected) < 1e-6
    )
    msg = (
        f"Harbor nop={nop_score:.1f}, oracle={oracle_score:.1f}"
        if passed
        else f"Harbor gate failed: expected nop={config.thresholds.nop_expected}, "
        f"oracle={config.thresholds.oracle_expected}; got nop={nop_score}, oracle={oracle_score}"
    )

    harbor_res = HarborGateResult(
        task_id=task_id,
        nop_reward=nop_score,
        oracle_reward=oracle_score,
        passed=passed,
        nop_job_dir=str(jobs_dir / nop_job),
        oracle_job_dir=str(jobs_dir / oracle_job),
        reason=msg,
    )
    gate_res = GateResult(
        gate_name="harbor",
        candidate_id=candidate_id,
        status=GateStatus.PASS if passed else GateStatus.FAIL,
        score=1.0 if passed else 0.0,
        reason=msg,
        details={"nop": nop_score, "oracle": oracle_score},
    )
    if ledger is not None and run_id is not None:
        ledger.record_gate_result(run_id, gate_res)
        if not passed:
            ledger.record_failure_case(
                run_id,
                FailureCase(
                    candidate_id=candidate_id,
                    stage="harbor",
                    reason=msg,
                    details=gate_res.details,
                ),
            )
    return gate_res, harbor_res
