"""Milestone A tests for tree-sitter repo intel, coverage map, Scout, and Novelty Gate."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from triangulate.agents.scout import ScoutError, propose_candidates
from triangulate.config import TriangulateConfig, load_config
from triangulate.gates.novelty import check_novelty
from triangulate.ledger import RunLedger
from triangulate.llm import LLMClient
from triangulate.repo.intel import UpstreamIntel, build_repo_intel
from triangulate.schemas import BehaviourAxis, Candidate, GateStatus, RunRecord


def _cfg(tmp_path: Path) -> TriangulateConfig:
    return load_config(
        overrides={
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


def test_tree_sitter_symbol_graph_and_coverage_map(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    pkg = repo / "src" / "samplepkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "class ParamType:\n"
        "    def convert(self, value):\n"
        "        return value\n\n"
        "def _internal_helper():\n"
        "    return 42\n\n"
        "@command()\n"
        "def cli_entry():\n"
        "    return _internal_helper()\n",
        encoding="utf-8",
    )
    cov_json = tmp_path / "cov.json"
    cov_json.write_text(
        json.dumps(
            {
                "files": {
                    "src/samplepkg/__init__.py": {
                        "summary": {
                            "covered_lines": 5,
                            "num_statements": 10,
                            "percent_covered": 50.0,
                        },
                        "missing_lines": [9, 10],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    intel = build_repo_intel(
        repo,
        "samplepkg",
        "a" * 40,
        coverage_json_path=cov_json,
        weak_threshold_pct=85.0,
    )
    qnames = {s.qualified_name for s in intel.symbols}
    assert "samplepkg.ParamType" in qnames
    assert "samplepkg.ParamType.convert" in qnames
    assert "samplepkg.cli_entry" in qnames
    assert "_internal_helper" in intel.internal_symbol_names
    assert "_internal_helper" not in " ".join(qnames)
    assert any(s.qualified_name == "samplepkg.cli_entry" for s in intel.weakly_covered_symbols)


def test_scout_proposes_diverse_features_and_drops_bugfixes(tmp_path: Path) -> None:
    axes = [
        "new_param_type",
        "cross_option_rule",
        "precedence_defaults",
        "help_ux",
        "completion",
        "group_alias",
    ]
    items = [
        {
            "title": f"Feature proposal {i}",
            "rationale": f"Adds new observable capability number {i} for CLI authors.",
            "extension_points": ["click.ParamType"],
            "behaviour_axis": axes[i % len(axes)],
            "source_symbols": ["click.types.ParamType"],
        }
        for i in range(1, 12)
    ]
    items.append(
        {
            "title": "Fix crash when value is None",
            "rationale": "Bug fix for a regression in parser.",
            "extension_points": ["click.Option"],
            "behaviour_axis": "cross_option_rule",
            "source_symbols": ["click.core.Option"],
        }
    )

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": json.dumps({"candidates": items})}]},
        )

    cfg = _cfg(tmp_path)
    llm = LLMClient(cfg, transport=httpx.MockTransport(handler), env={"ANTHROPIC_API_KEY": "k"})
    repo = tmp_path / "empty_repo"
    (repo / "src" / "click").mkdir(parents=True)
    (repo / "src" / "click" / "__init__.py").write_text("class ParamType:\n    pass\n", encoding="utf-8")
    intel = build_repo_intel(repo, "click", cfg.repo.commit)

    candidates = propose_candidates(llm, intel, cfg)
    assert len(candidates) == 11
    assert all("fix crash" not in c.title.lower() for c in candidates)

    # Too few candidates fails closed.
    def tiny_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": json.dumps({"candidates": items[:2]})}]},
        )

    tiny_cfg = load_config(
        overrides={
            "llm": {"provider": "anthropic", "cache_dir": str(tmp_path / "tiny_cache")},
        },
        env={},
    )
    tiny_llm = LLMClient(tiny_cfg, transport=httpx.MockTransport(tiny_handler), env={"ANTHROPIC_API_KEY": "k"})
    with pytest.raises(ScoutError, match="minimum required"):
        propose_candidates(tiny_llm, intel, tiny_cfg)


def test_novelty_gate_keeps_novel_and_drops_shipped(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    upstream = UpstreamIntel(
        base_commit=cfg.repo.commit,
        tags=["8.5.1", "8.6.0"],
        upstream_commits=["1234abc Add DurationType parameter support"],
        changelog_excerpt="Version 8.6.0\n- Added DurationType parameter type.\n",
    )
    cand_shipped = Candidate(
        candidate_id="c1",
        repo="click",
        base_commit=cfg.repo.commit,
        title="DurationType parameter support",
        rationale="Parse duration strings like 5m or 2h into timedelta.",
        extension_points=["click.ParamType"],
        behaviour_axis=BehaviourAxis.NEW_PARAM_TYPE,
    )
    cand_novel = Candidate(
        candidate_id="c2",
        repo="click",
        base_commit=cfg.repo.commit,
        title="Mutually exclusive option group declaration",
        rationale="Allow options to declare conflicts_with peers.",
        extension_points=["click.Option"],
        behaviour_axis=BehaviourAxis.CROSS_OPTION_RULE,
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        user_text = body["messages"][0]["content"]
        shipped = "Candidate: DurationType" in user_text
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "already_shipped": shipped,
                                "confidence": 0.95,
                                "reason": "Present in 8.6.0 changelog" if shipped else "Not present upstream",
                            }
                        ),
                    }
                ]
            },
        )

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler), env={"ANTHROPIC_API_KEY": "k"})
    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="r1",
                repo_name="click",
                base_commit=cfg.repo.commit,
                n_tasks=5,
                seed=42,
                provider="anthropic",
                status="running",
            ),
            config_json="{}",
        )
        res1 = check_novelty(cand_shipped, upstream, llm, run_id="r1", ledger=ledger)
        res2 = check_novelty(cand_novel, upstream, llm, run_id="r1", ledger=ledger)
        failures = ledger.list_failure_cases("r1")

    assert res1.status == GateStatus.FAIL
    assert res2.status == GateStatus.PASS
    assert len(failures) == 1
    assert failures[0].candidate_id == "c1"
    assert failures[0].stage == "novelty"
