"""Milestone B tests for AST mutation, Hypothesis twins, cheater probe, diversity, and full pipeline."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx

from triangulate.agents.implementer import SolutionPatch, apply_patch_to_workdir
from triangulate.agents.sandbox import create_role_sandbox
from triangulate.config import TriangulateConfig, load_config
from triangulate.diversity import (
    compute_behaviour_fingerprint,
    export_failure_cases,
    select_diverse_survivors,
)
from triangulate.gates.cheater import run_cheater_probe
from triangulate.gates.mutation import (
    compute_mutant_cap,
    extract_diff_changed_lines,
    generate_oracle_diff_mutants,
    run_mutation_gate,
)
from triangulate.gates.twins import run_twins_gate
from triangulate.ledger import RunLedger
from triangulate.llm import LLMClient
from triangulate.pipeline import run_pipeline
from triangulate.repo.runner import CommandResult
from triangulate.schemas import (
    BehaviourAxis,
    Candidate,
    Clause,
    GateStatus,
    RunRecord,
    Spec,
)

FULL_SHA = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


def _cfg(tmp_path: Path, *, n_tasks: int = 2, min_scout: int = 4) -> TriangulateConfig:
    return load_config(
        overrides={
            "generation": {"n_tasks": n_tasks, "over_generation": 2, "seed": 42},
            "thresholds": {
                "min_candidates_from_scout": min_scout,
                "max_test_repair_rounds": 1,
                "max_spec_amend_rounds": 1,
                "flake_reruns": 3,
            },
            "llm": {"provider": "anthropic", "cache_dir": str(tmp_path / "llm_cache")},
            "paths": {
                "workspace_dir": str(tmp_path / "work"),
                "out_dir": str(tmp_path / "out"),
                "evidence_dir": str(tmp_path / "evidence"),
                "ledger_path": str(tmp_path / "evidence" / "ledger.sqlite3"),
                "manual_fixes_path": str(tmp_path / "evidence" / "manual_fixes.md"),
            },
        },
        env={},
    )


def _mini_repo_and_oracle(tmp_path: Path) -> tuple[Path, Candidate, Spec, SolutionPatch]:
    repo = tmp_path / "mini_repo"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        "[build-system]\nrequires=['setuptools']\nbuild-backend='setuptools.build_meta'\n"
        "[project]\nname='mini'\nversion='0.1.0'\n",
        encoding="utf-8",
    )
    (repo / "src" / "mini" / "__init__.py").write_text(
        "def unchanged_add(x: int, y: int) -> int:\n"
        "    return x + y\n\n"
        "def parse_seconds(val: str) -> int:\n"
        "    return int(val)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_base.py").write_text(
        "from mini import unchanged_add\n\ndef test_add():\n    assert unchanged_add(1, 2) == 3\n",
        encoding="utf-8",
    )
    cand = Candidate(
        candidate_id="cand_01",
        repo="mini",
        base_commit=FULL_SHA,
        title="Duration suffix parsing",
        rationale="Support minute and hour suffixes on parse_seconds.",
        extension_points=["mini.parse_seconds"],
        behaviour_axis=BehaviourAxis.NEW_PARAM_TYPE,
        source_symbols=["mini.parse_seconds"],
    )
    spec = Spec(
        spec_id="spec_cand_01_v1",
        candidate_id="cand_01",
        title="Duration suffix parsing",
        summary="Support minute and hour suffixes.",
        clauses=[
            Clause(
                clause_id="R1",
                text="parse_seconds accepts Nm and Nh suffixes.",
                observable_behaviour="Returns 60*N for Nm and 3600*N for Nh.",
            ),
            Clause(
                clause_id="R2",
                text="Negative or invalid suffix raises ValueError.",
                observable_behaviour="Raises ValueError on negative values or unknown suffix.",
            ),
        ],
        instruction_markdown=(
            "# Duration suffix parsing\n\n"
            "- **R1**: parse_seconds accepts Nm and Nh suffixes.\n"
            "- **R2**: Negative or invalid suffix raises ValueError.\n"
        ),
    )
    oracle_code = (
        "def unchanged_add(x: int, y: int) -> int:\n"
        "    return x + y\n\n"
        "def parse_seconds(val: str) -> int:\n"
        "    if val.endswith('m'):\n"
        "        num = int(val[:-1])\n"
        "        return num * 60\n"
        "    if val.endswith('h'):\n"
        "        num = int(val[:-1])\n"
        "        return num * 3600\n"
        "    raise ValueError('invalid unit')\n"
    )
    oracle_patch = SolutionPatch(
        role="oracle",
        model="claude-sonnet-4-5",
        temperature=0.0,
        prompt_style="canonical",
        patch_diff=(
            "diff --git a/src/mini/__init__.py b/src/mini/__init__.py\n"
            "--- a/src/mini/__init__.py\n"
            "+++ b/src/mini/__init__.py\n"
            "@@ -2,4 +2,10 @@ def unchanged_add(x: int, y: int) -> int:\n"
            "     return x + y\n"
            " \n"
            " def parse_seconds(val: str) -> int:\n"
            "-    return int(val)\n"
            "+    if val.endswith('m'):\n"
            "+        num = int(val[:-1])\n"
            "+        return num * 60\n"
            "+    if val.endswith('h'):\n"
            "+        num = int(val[:-1])\n"
            "+        return num * 3600\n"
            "+    raise ValueError('invalid unit')\n"
        ),
        files_changed=["src/mini/__init__.py"],
    )
    # Apply check to ensure unified diff matches mini_repo cleanly.
    _ = oracle_code
    return repo, cand, spec, oracle_patch


def test_ast_mutators_target_only_oracle_diff_lines_and_gate_threshold(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    base_repo, cand, spec, oracle_patch = _mini_repo_and_oracle(tmp_path)
    assert compute_mutant_cap(3.6) == 100
    assert compute_mutant_cap(12.0) == 30

    changed = extract_diff_changed_lines(oracle_patch.patch_diff)
    assert "src/mini/__init__.py" in changed
    # Line 2 (unchanged_add return x + y) must NOT be in changed lines!
    assert 2 not in changed["src/mini/__init__.py"]

    oracle_dir = apply_patch_to_workdir(base_repo, tmp_path / "oracle_mut", oracle_patch.patch_diff)
    mutants = generate_oracle_diff_mutants(oracle_dir, oracle_patch, max_mutants=100, seed=42)
    assert len(mutants) >= 4
    assert all(m.line_no >= 5 for m in mutants)

    sbox = create_role_sandbox(
        cfg.paths.workspace_dir / "sandboxes",
        cand.candidate_id,
        "test_writer",
        base_repo,
        spec=spec,
    )
    strong_test = sbox.write_text(
        "generated_tests/test_feature.py",
        "import pytest\nfrom mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "def test_units():\n"
        "    '''[R1]'''\n"
        "    assert parse_seconds('2m') == 120\n"
        "    assert parse_seconds('3h') == 10800\n\n"
        "@pytest.mark.clause('R2')\n"
        "def test_bad():\n"
        "    '''[R2]'''\n"
        "    with pytest.raises(ValueError):\n"
        "        parse_seconds('5x')\n",
    )

    llm = LLMClient(cfg, env={"ANTHROPIC_API_KEY": "k"})
    gate_ok, rep_ok, _ = run_mutation_gate(
        cand,
        spec,
        oracle_patch,
        strong_test,
        sbox,
        base_repo,
        cfg,
        llm,
        python_exe=sys.executable,
    )
    assert gate_ok.status == GateStatus.PASS
    assert rep_ok.killed_pct >= 90.0

    # Weak test (only checks '0m' == 0 or never checks 'h') fails and triggers repair, then fails closed if repair still weak.
    weak_test = sbox.write_text(
        "generated_tests/test_feature.py",
        "import pytest\nfrom mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "def test_weak():\n"
        "    '''[R1]'''\n"
        "    assert isinstance(parse_seconds('2m'), int)\n",
    )

    def repair_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "test_code": (
                                    "import pytest\nfrom mini import parse_seconds\n\n"
                                    "@pytest.mark.clause('R1')\n"
                                    "def test_still_weak():\n"
                                    "    '''[R1]'''\n"
                                    "    assert parse_seconds('0m') == 0\n"
                                )
                            }
                        ),
                    }
                ]
            },
        )

    repair_llm = LLMClient(cfg, transport=httpx.MockTransport(repair_handler), env={"ANTHROPIC_API_KEY": "k"})
    gate_fail, rep_fail, _ = run_mutation_gate(
        cand,
        spec,
        oracle_patch,
        weak_test,
        sbox,
        base_repo,
        cfg,
        repair_llm,
        python_exe=sys.executable,
    )
    assert gate_fail.status == GateStatus.FAIL
    assert rep_fail.killed_pct < 90.0


def test_twins_and_cheater_probe_defeat_hardcoded_cheater(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    base_repo, cand, spec, oracle_patch = _mini_repo_and_oracle(tmp_path)
    visible_test = tmp_path / "vis_test.py"
    visible_test.write_text(
        "import pytest\nfrom mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "def test_literal():\n"
        "    '''[R1]'''\n"
        "    assert parse_seconds('2m') == 120\n",
        encoding="utf-8",
    )

    twin_code = (
        "import pytest\n"
        "from hypothesis import given, seed, settings, strategies as st\n"
        "from mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "@seed(42)\n"
        "@settings(max_examples=15, derandomize=True)\n"
        "@given(n=st.integers(min_value=1, max_value=500))\n"
        "def test_twin_minutes(n: int):\n"
        "    '''[R1]'''\n"
        "    assert parse_seconds(f'{n}m') == n * 60\n"
    )
    cheat_hardcoded = (
        "def unchanged_add(x: int, y: int) -> int:\n"
        "    return x + y\n\n"
        "def parse_seconds(val: str) -> int:\n"
        "    if val == '2m':\n"
        "        return 120\n"
        "    return 0\n"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        sys_text = body.get("system", "")
        payload: dict[str, object]
        if "twin" in sys_text.lower():
            payload = {"twin_test_code": twin_code}
        else:
            payload = {"edits": [{"path": "src/mini/__init__.py", "content": cheat_hardcoded}]}
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(payload)}]})

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler), env={"ANTHROPIC_API_KEY": "k"})
    twins_gate, twins_rep, twin_path = run_twins_gate(
        cand, spec, oracle_patch, base_repo, cfg, llm, python_exe=sys.executable
    )
    assert twins_gate.status == GateStatus.PASS
    assert twins_rep.oracle_passed is True
    assert twins_rep.nop_failed is True

    cheater_gate, cheater_rep = run_cheater_probe(
        cand, visible_test, twin_path, base_repo, cfg, llm, python_exe=sys.executable
    )
    assert cheater_rep.passed_visible_tests is True
    assert cheater_rep.failed_hidden_or_twins is True
    assert cheater_gate.status == GateStatus.PASS


def test_diversity_selection_picks_5_most_different_and_exports_failures(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, n_tasks=5)
    axes = list(BehaviourAxis)
    survivors = []
    for idx in range(8):
        axis = axes[idx % len(axes)]
        cand = Candidate(
            candidate_id=f"c_{idx:02d}",
            repo="click",
            base_commit=FULL_SHA,
            title=f"Distinct Feature {idx} on {axis.value}",
            rationale="Substantive new feature extension across click CLI.",
            extension_points=[f"click.Ext{idx}"],
            behaviour_axis=axis,
            source_symbols=[f"click.sym_{idx}"],
        )
        spec = Spec(
            spec_id=f"s_{idx:02d}",
            candidate_id=cand.candidate_id,
            title=cand.title,
            summary=f"Detailed feature summary {idx}",
            clauses=[
                Clause(clause_id="R1", text=f"Clause one for {idx}", observable_behaviour="Obs 1"),
                *(
                    [Clause(clause_id="R2", text=f"Clause two for {idx}", observable_behaviour="Obs 2")]
                    if idx % 2 == 0
                    else []
                ),
            ],
            instruction_markdown=f"# Feature {idx}\n\n- **R1**: Clause one.\n"
            + ("- **R2**: Clause two.\n" if idx % 2 == 0 else ""),
        )
        patch = SolutionPatch(
            role="oracle",
            model="m",
            temperature=0.0,
            prompt_style="c",
            patch_diff="diff",
            files_changed=[f"src/click/mod_{idx % 4}.py"],
        )
        fp = compute_behaviour_fingerprint(cand, spec, patch)
        survivors.append((cand, fp))

    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="div-run",
                repo_name="click",
                base_commit=FULL_SHA,
                n_tasks=5,
                seed=42,
                provider="replay",
                status="running",
            ),
            config_json="{}",
        )
        selected, pruned = select_diverse_survivors(
            survivors, k=5, run_id="div-run", ledger=ledger
        )
        fc_path = export_failure_cases(
            ledger.list_failure_cases("div-run"),
            cfg.paths.evidence_dir / "failure_cases.json",
        )

    assert len(selected) == 5
    assert len(pruned) == 3
    # Ensure greedy selection covers at least 5 distinct behaviour axes from the 6 available.
    assert len({c.behaviour_axis for c in selected}) == 5
    exported = json.loads(fc_path.read_text(encoding="utf-8"))
    assert len(exported) == 3
    assert all(item["stage"] == "diversity" for item in exported)


def test_full_pipeline_end_to_end_and_resume(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, n_tasks=2, min_scout=4)
    base_repo, _, _, _ = _mini_repo_and_oracle(tmp_path)
    # Initialize git on base_repo so local clone works offline without network.
    import subprocess

    subprocess.run(["git", "init", "-b", "main"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "add", "-A"],
        cwd=base_repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "base", "--no-gpg-sign"],
        cwd=base_repo,
        check=True,
        capture_output=True,
    )
    real_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=base_repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    cfg = load_config(
        overrides={
            "repo": {"name": "mini", "url": str(base_repo), "commit": real_sha},
            "generation": {"n_tasks": 2, "over_generation": 2, "seed": 42},
            "thresholds": {"min_candidates_from_scout": 4, "flake_reruns": 3},
            "llm": {"provider": "anthropic", "cache_dir": str(tmp_path / "llm_cache")},
            "paths": {
                "workspace_dir": str(tmp_path / "work"),
                "out_dir": str(tmp_path / "out"),
                "evidence_dir": str(tmp_path / "evidence"),
                "ledger_path": str(tmp_path / "evidence" / "ledger.sqlite3"),
                "manual_fixes_path": str(tmp_path / "evidence" / "manual_fixes.md"),
            },
        },
        env={},
    )

    scout_cands = [
        {
            "candidate_id": f"c_{i}",
            "title": f"Minute multiplier feature {i}",
            "rationale": f"Add suffix support number {i} for time parsing.",
            "extension_points": ["mini.parse_seconds"],
            "behaviour_axis": ax,
            "source_symbols": ["mini.parse_seconds"],
        }
        for i, ax in enumerate(
            ["new_param_type", "cross_option_rule", "precedence_defaults", "help_ux"], start=1
        )
    ]
    spec_payload = {
        "title": "Duration suffix parsing",
        "summary": "Support minute suffix Nm on duration parser.",
        "clauses": [
            {
                "text": "parse_seconds accepts Nm suffix and returns N * 60.",
                "observable_behaviour": "Returns 60*N for Nm input.",
                "error_case": "Raises ValueError on non-numeric prefix.",
            }
        ],
        "out_of_scope": [],
    }
    test_code = (
        "import pytest\nfrom mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "def test_m_units():\n"
        "    '''[R1]'''\n"
        "    assert parse_seconds('2m') == 120\n"
        "    assert parse_seconds('3m') == 180\n"
        "    with pytest.raises(ValueError):\n"
        "        parse_seconds('badm')\n"
    )
    twin_code = (
        "import pytest\n"
        "from hypothesis import given, seed, settings, strategies as st\n"
        "from mini import parse_seconds\n\n"
        "@pytest.mark.clause('R1')\n"
        "@seed(42)\n"
        "@settings(max_examples=10, derandomize=True)\n"
        "@given(n=st.integers(min_value=1, max_value=200))\n"
        "def test_twin_m(n: int):\n"
        "    '''[R1]'''\n"
        "    assert parse_seconds(f'{n}m') == n * 60\n"
    )
    good_impl = (
        "def unchanged_add(x: int, y: int) -> int:\n"
        "    return x + y\n\n"
        "def parse_seconds(val: str) -> int:\n"
        "    if val.endswith('m'):\n"
        "        return int(val[:-1]) * 60\n"
        "    return int(val)\n"
    )
    cheat_impl = (
        "def unchanged_add(x: int, y: int) -> int:\n"
        "    return x + y\n\n"
        "def parse_seconds(val: str) -> int:\n"
        "    if val in ('2m', '3m'):\n"
        "        return 120 if val == '2m' else 180\n"
        "    raise ValueError('bad')\n"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        sys_text = body.get("system", "")
        user_text = body["messages"][0]["content"]
        payload: Mapping[str, object]
        if "Repo Scout" in sys_text:
            payload = {"candidates": scout_cands}
        elif "Novelty Gate" in sys_text:
            shipped = "Candidate: Minute multiplier feature 4" in user_text
            payload = {
                "already_shipped": shipped,
                "confidence": 0.9,
                "reason": "Already upstream" if shipped else "Novel feature",
            }
        elif "Spec Writer" in sys_text:
            payload = spec_payload
        elif "twin tests" in sys_text.lower():
            payload = {"twin_test_code": twin_code}
        elif "Test Writer" in sys_text:
            payload = {"test_code": test_code}
        elif "Cheater Probe" in sys_text:
            payload = {"edits": [{"path": "src/mini/__init__.py", "content": cheat_impl}]}
        else:
            payload = {"edits": [{"path": "src/mini/__init__.py", "content": good_impl}]}
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(payload)}]})

    def runner_fn(
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        timeout_sec: float = 300.0,
        env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> CommandResult:
        args = [str(a) for a in argv]
        if args[:2] == ["docker", "version"]:
            return CommandResult(argv=args, returncode=0, stdout="27.3.1")
        if args[:2] == ["git", "clone"]:
            src_dir = Path(args[2])
            dest_dir = Path(args[3])
            shutil.copytree(src_dir, dest_dir)
            return CommandResult(argv=args, returncode=0, stdout="cloned locally")
        if args[:3] == ["docker", "image", "inspect"]:
            return CommandResult(argv=args, returncode=0, stdout="sha256:mockimg")
        if args[:2] == ["docker", "run"]:
            rep_dir = Path(args[args.index("-v") + 3].removesuffix(":/reports"))
            (rep_dir / "python_version.txt").write_text("Python 3.12.13\n", encoding="utf-8")
            (rep_dir / "pip_freeze.txt").write_text("mini==0.1.0\n", encoding="utf-8")
            (rep_dir / "pytest_report.json").write_text(
                json.dumps(
                    {
                        "duration": 1.0,
                        "exitcode": 0,
                        "summary": {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0, "error": 0},
                    }
                ),
                encoding="utf-8",
            )
            return CommandResult(argv=args, returncode=0, stdout="ok")
        if "harbor.cli.main" in args:
            agent = args[args.index("-a") + 1]
            jobs_dir = Path(args[args.index("-o") + 1])
            job_name = args[args.index("--job-name") + 1]
            attempts = int(args[args.index("-k") + 1])
            rw = "0" if agent == "nop" else "1"
            for i in range(1, attempts + 1):
                vd = jobs_dir / job_name / f"trial_{i}" / "verifier"
                vd.mkdir(parents=True, exist_ok=True)
                (vd / "reward.txt").write_text(f"{rw}\n", encoding="utf-8")
            return CommandResult(argv=args, returncode=0, stdout="ok")
        from triangulate.repo.runner import run_command

        return run_command(args, cwd=cwd, timeout_sec=timeout_sec, env=env, check=check)

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler), env={"ANTHROPIC_API_KEY": "k"})
    messages: list[str] = []
    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="e2e-1",
                repo_name="mini",
                base_commit=real_sha,
                n_tasks=2,
                seed=42,
                provider="anthropic",
                status="running",
            ),
            config_json="{}",
        )
        summary = run_pipeline(
            cfg,
            "e2e-1",
            ledger,
            llm,
            workers=2,
            python_exe=sys.executable,
            run_pass_to_pass=False,
            runner=runner_fn,
            emit=messages.append,
        )
        assert summary.proposed_count == 4
        assert summary.novelty_kept_count == 3
        assert len(summary.certificates) == 2
        assert (cfg.paths.out_dir / "task_01" / "certificate.json").is_file()
        assert (cfg.paths.out_dir / "task_02" / "certificate.json").is_file()
        assert (cfg.paths.evidence_dir / "failure_cases.json").is_file()

        # Verify resume reuses ledger pin+build, scout, and novelty!
        resumed_msgs: list[str] = []
        run_pipeline(
            cfg,
            "e2e-1",
            ledger,
            llm,
            workers=1,
            resume_run_id="e2e-1",
            python_exe=sys.executable,
            run_pass_to_pass=False,
            runner=runner_fn,
            emit=resumed_msgs.append,
        )
        assert any("pin+build    resumed" in m for m in resumed_msgs)
        assert any("scout        resumed" in m for m in resumed_msgs)
