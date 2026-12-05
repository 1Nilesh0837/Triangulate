"""End-to-end 8-stage Triangulate pipeline orchestrator with resume and worker parallelism."""

from __future__ import annotations

import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from triangulate.agents.implementer import (
    SolutionPatch,
    generate_oracle_and_implementations,
)
from triangulate.agents.sandbox import create_triangulation_sandboxes
from triangulate.agents.scout import propose_candidates
from triangulate.agents.spec_writer import SpecLintError, write_spec
from triangulate.agents.test_writer import TestAuditError, generate_tests
from triangulate.certificate import build_certificate, write_certificate
from triangulate.config import TriangulateConfig
from triangulate.diversity import (
    compute_behaviour_fingerprint,
    export_failure_cases,
    select_diverse_survivors,
)
from triangulate.gates.cheater import run_cheater_probe
from triangulate.gates.flake import run_flake_gate
from triangulate.gates.harbor_gate import run_harbor_gate
from triangulate.gates.mutation import run_mutation_gate
from triangulate.gates.novelty import check_novelty
from triangulate.gates.triangulate import run_triangulation
from triangulate.gates.twins import run_twins_gate
from triangulate.ledger import RunLedger
from triangulate.llm.client import LLMClient
from triangulate.logging_utils import get_logger
from triangulate.packager import package_harbor_task
from triangulate.repo.intel import build_repo_intel, collect_upstream_intel
from triangulate.repo.pin import pin_and_build
from triangulate.repo.runner import RunnerFn, run_command
from triangulate.schemas import (
    AgreementMatrix,
    BehaviourFingerprint,
    Candidate,
    Certificate,
    CheaterReport,
    FailureCase,
    GateResult,
    GateStatus,
    MutationReport,
    Spec,
    SuiteBuildRecord,
    TwinsReport,
)

logger = get_logger(__name__)


@dataclass
class CandidateSurvivor:
    """Candidate that cleared spec, blind build, triangulation, mutation, twins, and cheater."""

    candidate: Candidate
    novelty_result: GateResult
    spec: Spec
    oracle_patch: SolutionPatch
    test_path: Path
    twin_test_path: Path
    agreement: AgreementMatrix
    mutation_report: MutationReport
    twins_report: TwinsReport
    cheater_report: CheaterReport
    fingerprint: BehaviourFingerprint


@dataclass
class PipelineSummary:
    """Real observed counts and certified outputs from a pipeline execution."""

    run_id: str
    suite_build: SuiteBuildRecord
    proposed_count: int
    novelty_kept_count: int
    survivor_count: int
    certificates: list[Certificate]
    failure_cases: list[FailureCase]


def _process_candidate(
    cand: Candidate,
    novelty_res: GateResult,
    config: TriangulateConfig,
    llm: LLMClient,
    ledger: RunLedger,
    run_id: str,
    repo_dir: Path,
    internal_symbols: set[str],
    *,
    python_exe: str,
    suite_duration_sec: float,
    run_pass_to_pass: bool,
    runner: RunnerFn,
    emit: Callable[[str], None],
) -> CandidateSurvivor | None:
    """Execute stages [4/8]..[7/8] for a single novelty-approved candidate."""
    cid = cand.candidate_id

    # [4/8] Spec Writer + lint
    try:
        spec = write_spec(llm, cand, internal_symbols=internal_symbols)
    except (SpecLintError, Exception) as exc:
        reason = f"Spec Writer rejected: {exc}"
        ledger.upsert_candidate(run_id, cand, status="dropped_spec")
        ledger.record_failure_case(
            run_id, FailureCase(candidate_id=cid, stage="spec", reason=reason)
        )
        emit(f"[4/8] spec         {cid} DROPPED ({exc})")
        return None
    emit(f"[4/8] spec         {cid} clauses R1..R{len(spec.clauses)}")

    # [5/8] Blind Build in isolated sandboxes
    sandboxes = create_triangulation_sandboxes(
        config.paths.workspace_dir / "sandboxes",
        cid,
        repo_dir,
        spec,
        n_implementers=len(config.llm.roles.implementers),
    )
    try:
        test_path, _ = generate_tests(llm, spec, sandboxes["test_writer"])
        oracle_patch, impl_patches = generate_oracle_and_implementations(
            llm, config, spec, sandboxes, runner=runner
        )
    except (TestAuditError, Exception) as exc:
        reason = f"Blind build failed: {exc}"
        ledger.upsert_candidate(run_id, cand, status="dropped_blind_build")
        ledger.record_failure_case(
            run_id, FailureCase(candidate_id=cid, stage="blind_build", reason=reason)
        )
        emit(f"[5/8] blind build  {cid} DROPPED ({exc})")
        return None
    emit(f"[5/8] blind build  {cid} tests + {len(impl_patches)} solutions")

    # [6/8] Triangulate
    tri_gate, matrix, final_spec, final_test, final_oracle, _ = run_triangulation(
        cand,
        spec,
        test_path,
        oracle_patch,
        impl_patches,
        sandboxes,
        repo_dir,
        config,
        llm,
        python_exe=python_exe,
        run_pass_to_pass=run_pass_to_pass,
        run_id=run_id,
        ledger=ledger,
        internal_symbols=internal_symbols,
        runner=runner,
    )
    if tri_gate.status != GateStatus.PASS:
        emit(f"[6/8] triangulate  {cid} DROPPED ({tri_gate.reason})")
        return None
    emit(f"[6/8] triangulate  {cid} {matrix.implementers_agree} agree")

    # [7/8] Harden: Twins -> Mutation -> Cheater Probe
    twins_gate, twins_report, twin_test_path = run_twins_gate(
        cand,
        final_spec,
        final_oracle,
        repo_dir,
        config,
        llm,
        python_exe=python_exe,
        run_id=run_id,
        ledger=ledger,
        runner=runner,
    )
    if twins_gate.status != GateStatus.PASS:
        emit(f"[7/8] harden       {cid} DROPPED twins ({twins_report.reason})")
        return None

    mut_gate, mut_report, final_test = run_mutation_gate(
        cand,
        final_spec,
        final_oracle,
        final_test,
        sandboxes["test_writer"],
        repo_dir,
        config,
        llm,
        twin_test_file_path=twin_test_path,
        suite_duration_sec=suite_duration_sec,
        python_exe=python_exe,
        max_workers=2,
        run_id=run_id,
        ledger=ledger,
        runner=runner,
    )
    if mut_gate.status != GateStatus.PASS:
        emit(f"[7/8] harden       {cid} DROPPED mutation ({mut_report.killed_pct:.1f}%)")
        return None

    cheater_gate, cheater_report = run_cheater_probe(
        cand,
        final_test,
        twin_test_path,
        repo_dir,
        config,
        llm,
        python_exe=python_exe,
        run_id=run_id,
        ledger=ledger,
        runner=runner,
    )
    if cheater_gate.status != GateStatus.PASS:
        emit(f"[7/8] harden       {cid} DROPPED cheater ({cheater_report.reason})")
        return None

    emit(
        f"[7/8] harden       {cid} mutants killed {mut_report.killed_pct:.1f}% "
        "| twins ok | cheater blocked"
    )
    fp = compute_behaviour_fingerprint(cand, final_spec, final_oracle)
    return CandidateSurvivor(
        candidate=cand,
        novelty_result=novelty_res,
        spec=final_spec,
        oracle_patch=final_oracle,
        test_path=final_test,
        twin_test_path=twin_test_path,
        agreement=matrix,
        mutation_report=mut_report,
        twins_report=twins_report,
        cheater_report=cheater_report,
        fingerprint=fp,
    )


def run_pipeline(
    config: TriangulateConfig,
    run_id: str,
    ledger: RunLedger,
    llm: LLMClient,
    *,
    local_dev: bool = False,
    workers: int = 2,
    resume_run_id: str | None = None,
    python_exe: str | None = None,
    run_pass_to_pass: bool = True,
    runner: RunnerFn = run_command,
    emit: Callable[[str], None] = print,
) -> PipelineSummary:
    """Execute stages [1/8]..[8/8] with fail-closed gates, resume, and diversity selection."""
    active_run_id = resume_run_id or run_id
    short_sha = config.repo.commit[:8]
    repo_dir = config.paths.workspace_dir.resolve() / "repos" / f"{config.repo.name}-{short_sha}"

    # [1/8] pin+build (skip if already green in ledger on resume)
    existing_builds = ledger.get_suite_builds(active_run_id) if resume_run_id else []
    if existing_builds and existing_builds[-1].is_green:
        build_record = existing_builds[-1]
        emit(
            f"[1/8] pin+build    resumed ({build_record.passed} passed, "
            f"{build_record.skipped} skipped, mode={build_record.mode})"
        )
    else:
        build_record = pin_and_build(
            config, active_run_id, ledger=ledger, local_dev=local_dev, runner=runner
        )
        emit(
            f"[1/8] pin+build    ok, suite green ({build_record.passed} passed, "
            f"{build_record.skipped} skipped) [mode={build_record.mode}, certifiable={build_record.certifiable}]"
        )

    py_bin = python_exe
    if py_bin is None:
        venv_py = config.paths.workspace_dir.resolve() / "venvs" / f"{config.repo.name}-{short_sha}" / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        py_bin = str(venv_py) if venv_py.is_file() else sys.executable

    # [2/8] repo intel + scout
    intel = build_repo_intel(repo_dir, config.repo.name, config.repo.commit, runner=runner)
    internal_symbols = set(intel.internal_symbol_names)
    upstream = collect_upstream_intel(repo_dir, config.repo.commit, runner=runner)

    existing_cands = ledger.list_candidates(active_run_id) if resume_run_id else []
    if existing_cands:
        candidates = [c for c, _ in existing_cands]
        emit(f"[2/8] scout        resumed {len(candidates)} candidates")
    else:
        candidates = propose_candidates(llm, intel, config, run_id=active_run_id, ledger=ledger)
        emit(f"[2/8] scout        {len(candidates)} candidates")

    # [3/8] novelty
    kept: list[tuple[Candidate, GateResult]] = []
    dropped_novelty = 0
    for cand in candidates:
        prior = ledger.get_gate_result(active_run_id, cand.candidate_id, "novelty") if resume_run_id else None
        nov_res = prior or check_novelty(
            cand, upstream, llm, repo_dir=repo_dir, run_id=active_run_id, ledger=ledger, runner=runner
        )
        if nov_res.status == GateStatus.PASS:
            kept.append((cand, nov_res))
        else:
            dropped_novelty += 1
    emit(f"[3/8] novelty      {len(kept)} kept, {dropped_novelty} dropped")

    # [4/8]..[7/8] spec + blind build + triangulate + harden
    survivor_cap = max(
        config.generation.n_tasks,
        config.generation.n_tasks * config.generation.over_generation,
    )
    survivors: list[CandidateSurvivor] = []
    if max(1, workers) == 1:
        for cand, nov_res in kept:
            if len(survivors) >= survivor_cap:
                break
            result = _process_candidate(
                cand,
                nov_res,
                config,
                llm,
                ledger,
                active_run_id,
                repo_dir,
                internal_symbols,
                python_exe=py_bin,
                suite_duration_sec=build_record.duration_sec,
                run_pass_to_pass=run_pass_to_pass,
                runner=runner,
                emit=emit,
            )
            if result is not None:
                survivors.append(result)
    else:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(
                    _process_candidate,
                    cand,
                    nov_res,
                    config,
                    llm,
                    ledger,
                    active_run_id,
                    repo_dir,
                    internal_symbols,
                    python_exe=py_bin,
                    suite_duration_sec=build_record.duration_sec,
                    run_pass_to_pass=run_pass_to_pass,
                    runner=runner,
                    emit=emit,
                ): cand
                for cand, nov_res in kept
            }
            for fut in as_completed(futures):
                result = fut.result()
                if result is not None:
                    survivors.append(result)

    # [8/8] Diversity selection + Harbor packaging & certification
    fp_pairs = [(s.candidate, s.fingerprint) for s in survivors]
    selected_cands, _ = select_diverse_survivors(
        fp_pairs, k=config.generation.n_tasks, run_id=active_run_id, ledger=ledger
    )
    selected_ids = {c.candidate_id for c in selected_cands}
    chosen = [s for s in survivors if s.candidate.candidate_id in selected_ids]
    chosen.sort(key=lambda s: s.candidate.candidate_id)

    if not build_record.certifiable or build_record.mode != "docker":
        preview_dir = config.paths.workspace_dir.resolve() / "preview_packages"
        for idx, surv in enumerate(chosen, start=1):
            task_id = f"task_{idx:02d}"
            pkg = package_harbor_task(
                task_id,
                surv.candidate,
                surv.spec,
                surv.oracle_patch,
                surv.test_path,
                repo_dir,
                config,
                twin_test_file_path=surv.twin_test_path,
                out_dir=preview_dir,
                strict_lint=True,
            )
            emit(f"[8/8] preview-lint {task_id} ok -> {pkg.task_dir}")
        failure_cases = ledger.list_failure_cases(active_run_id)
        export_failure_cases(failure_cases, config.paths.evidence_dir / "failure_cases.json")
        build_record.ensure_certifiable()

    certificates: list[Certificate] = []
    for idx, surv in enumerate(chosen, start=1):
        task_id = f"task_{idx:02d}"
        pkg = package_harbor_task(
            task_id,
            surv.candidate,
            surv.spec,
            surv.oracle_patch,
            surv.test_path,
            repo_dir,
            config,
            twin_test_file_path=surv.twin_test_path,
            strict_lint=True,
        )
        h_gate, h_res = run_harbor_gate(
            pkg.task_dir,
            task_id,
            surv.candidate.candidate_id,
            build_record,
            config,
            run_id=active_run_id,
            ledger=ledger,
            runner=runner,
        )
        if h_gate.status != GateStatus.PASS:
            emit(f"[8/8] harbor       {task_id} FAILED ({h_res.reason})")
            continue

        f_gate, f_res = run_flake_gate(
            pkg.task_dir,
            task_id,
            surv.candidate.candidate_id,
            build_record,
            config,
            run_id=active_run_id,
            ledger=ledger,
            runner=runner,
        )
        if f_gate.status != GateStatus.PASS:
            emit(f"[8/8] harbor       {task_id} FAILED flakes ({f_res.flakes_observed}/{f_res.k_reruns})")
            continue

        cert = build_certificate(
            task_id=task_id,
            config=config,
            build_record=build_record,
            novelty_result=surv.novelty_result,
            spec=surv.spec,
            agreement=surv.agreement,
            mutation_report=surv.mutation_report,
            twins_report=surv.twins_report,
            cheater_report=surv.cheater_report,
            harbor_result=h_res,
            flake_report=f_res,
        )
        write_certificate(
            cert,
            config.paths.evidence_dir / task_id / "certificate.json",
            build_record=build_record,
            run_id=active_run_id,
            candidate_id=surv.candidate.candidate_id,
            ledger=ledger,
        )
        write_certificate(
            cert,
            pkg.task_dir / "certificate.json",
            build_record=build_record,
        )
        certificates.append(cert)
        emit(
            f"[8/8] harbor       {task_id} nop={h_res.nop_reward:.1f} | "
            f"oracle={h_res.oracle_reward:.1f} | flakes={cert.flakes}"
        )
        emit(f"{task_id} CERTIFIED -> {pkg.task_dir}")

    failure_cases = ledger.list_failure_cases(active_run_id)
    export_failure_cases(failure_cases, config.paths.evidence_dir / "failure_cases.json")

    return PipelineSummary(
        run_id=active_run_id,
        suite_build=build_record,
        proposed_count=len(candidates),
        novelty_kept_count=len(kept),
        survivor_count=len(survivors),
        certificates=certificates,
        failure_cases=failure_cases,
    )
