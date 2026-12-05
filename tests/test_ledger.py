"""Unit tests for the SQLite RunLedger."""

from __future__ import annotations

from pathlib import Path

from triangulate.ledger import RunLedger
from triangulate.schemas import (
    BehaviourAxis,
    Candidate,
    Certificate,
    FailureCase,
    GateResult,
    GateStatus,
    RunRecord,
    SuiteBuildRecord,
)


def test_ledger_persists_runs_builds_candidates_gates_and_certificates(tmp_path: Path) -> None:
    db_path = tmp_path / "evidence" / "ledger.sqlite3"
    run_id = "click-42-test"

    with RunLedger(db_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id=run_id,
                repo_name="click",
                base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
                n_tasks=5,
                seed=42,
                provider="replay",
                status="running",
            ),
            config_json="{}",
        )
        ledger.record_suite_build(
            SuiteBuildRecord(
                run_id=run_id,
                repo_name="click",
                base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
                passed=2434,
                failed=0,
                skipped=24,
                xfailed=1,
                errors=0,
                duration_sec=3.6,
                python_version="Python 3.12.13",
                pip_freeze_hash="b" * 64,
                image_id="sha256:deadbeef",
                working_tree_clean=True,
                is_green=True,
                mode="docker",
                certifiable=True,
            )
        )
        cand = Candidate(
            candidate_id="cand_01",
            repo="click",
            base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            title="Duration parameter type",
            rationale="Extend click.ParamType with duration parsing.",
            extension_points=["click.types.ParamType"],
            behaviour_axis=BehaviourAxis.PARAMETER_TYPE,
            source_symbols=["ParamType.convert"],
        )
        ledger.upsert_candidate(run_id, cand, status="kept")
        ledger.record_gate_result(
            run_id,
            GateResult(
                gate_name="novelty",
                candidate_id="cand_01",
                status=GateStatus.PASS,
                score=1.0,
                reason="Not present upstream.",
            ),
        )
        ledger.record_failure_case(
            run_id,
            FailureCase(
                candidate_id="cand_02",
                stage="novelty",
                reason="Already shipped in upstream tag.",
            ),
        )
        ledger.record_certificate(
            run_id,
            "cand_01",
            Certificate(
                task_id="task_01",
                repo="click",
                base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
                nop=0.0,
                oracle=1.0,
                solutions_agree="3/3",
                mutants_killed_pct=94.0,
                twin_tests_pass=True,
                cheater_failed=True,
                flakes="0/3",
                novelty_verified=True,
                spec_clauses=["R1", "R2"],
                tool_versions={"harbor": "0.25.0"},
                models_declared={"scout": "claude-sonnet-4-5"},
            ),
        )
        ledger.finish_run(run_id, status="completed")

    with RunLedger(db_path) as ledger:
        run_rec = ledger.get_run(run_id)
        assert run_rec is not None
        assert run_rec.status == "completed"
        builds = ledger.get_suite_builds(run_id)
        assert len(builds) == 1
        assert builds[0].passed == 2434
        failures = ledger.list_failure_cases(run_id)
        assert len(failures) == 1
        assert failures[0].candidate_id == "cand_02"
        certs = ledger.list_certificates(run_id)
        assert len(certs) == 1
        assert certs[0].task_id == "task_01"
