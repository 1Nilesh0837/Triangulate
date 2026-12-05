"""Phase 2: Novelty Gate checking upstream HEAD, tags, and changelog before accepting candidates."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from triangulate.llm.cache import LLMMessage
from triangulate.llm.client import LLMClient
from triangulate.llm.json_utils import parse_llm_json
from triangulate.logging_utils import get_logger
from triangulate.repo.intel import UpstreamIntel
from triangulate.repo.runner import RunnerFn, run_command
from triangulate.schemas import Candidate, FailureCase, GateResult, GateStatus

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger

logger = get_logger(__name__)

_STOPWORDS = frozenset(
    {
        "add",
        "support",
        "for",
        "the",
        "and",
        "with",
        "option",
        "options",
        "command",
        "click",
        "new",
        "feature",
        "parameter",
        "type",
        "allow",
    }
)


def _feature_keywords(candidate: Candidate) -> list[str]:
    tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", candidate.title.lower())
    return [tok for tok in tokens if tok not in _STOPWORDS]


def _search_upstream_text(
    candidate: Candidate,
    upstream: UpstreamIntel,
    repo_dir: Path | None,
    *,
    runner: RunnerFn,
) -> list[str]:
    """Collect matching lines from upstream commits, changelog, or post-base git grep."""
    keywords = _feature_keywords(candidate)
    if not keywords:
        return []

    hits: list[str] = []
    for commit_line in upstream.upstream_commits:
        lower_line = commit_line.lower()
        matched = [kw for kw in keywords if kw in lower_line]
        if len(matched) >= min(2, len(keywords)):
            hits.append(f"upstream commit: {commit_line}")

    for line in upstream.changelog_excerpt.splitlines():
        lower_line = line.lower()
        matched = [kw for kw in keywords if kw in lower_line]
        if len(matched) >= min(2, len(keywords)) and line.strip():
            hits.append(f"changelog: {line.strip()[:160]}")

    if repo_dir is not None and (repo_dir / ".git").is_dir() and upstream.upstream_commits:
        for kw in keywords[:3]:
            res = runner(
                ["git", "grep", "-i", "-n", kw, "HEAD"],
                cwd=repo_dir,
                timeout_sec=15.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                first_hit = res.stdout.splitlines()[0][:160]
                hits.append(f"git grep ({kw}): {first_hit}")

    return hits[:10]


def check_novelty(
    candidate: Candidate,
    upstream: UpstreamIntel,
    llm: LLMClient,
    *,
    repo_dir: Path | None = None,
    run_id: str | None = None,
    ledger: RunLedger | None = None,
    runner: RunnerFn = run_command,
) -> GateResult:
    """Verify candidate feature has not already shipped upstream; fail closed if present."""
    started = time.monotonic()
    evidence_hits = _search_upstream_text(candidate, upstream, repo_dir, runner=runner)

    system_msg = LLMMessage(
        role="system",
        content=(
            "You are the Triangulate Novelty Gate. Determine whether the proposed feature "
            "already exists in the pinned repository tags, changelog, or upstream commits.\n"
            "Respond with valid JSON ONLY:\n"
            '{"already_shipped": bool, "confidence": float, "reason": str}'
        ),
    )
    user_msg = LLMMessage(
        role="user",
        content=(
            f"Candidate: {candidate.title}\n"
            f"Axis: {candidate.behaviour_axis.value}\n"
            f"Rationale: {candidate.rationale}\n"
            f"Extension points: {', '.join(candidate.extension_points)}\n"
            f"Recent tags: {', '.join(upstream.tags[:15])}\n"
            f"Upstream commits after base:\n"
            + ("\n".join(upstream.upstream_commits[:30]) or "(none)")
            + "\nMatching text hits:\n"
            + ("\n".join(evidence_hits) or "(none)")
        ),
    )

    resp = llm.complete("classifier", [system_msg, user_msg], response_format="json")
    try:
        verdict: Any = parse_llm_json(resp.content)
    except ValueError as exc:
        elapsed = time.monotonic() - started
        result = GateResult(
            gate_name="novelty",
            candidate_id=candidate.candidate_id,
            status=GateStatus.ERROR,
            score=0.0,
            reason=f"Novelty classifier returned invalid JSON: {exc}",
            duration_sec=elapsed,
        )
        if ledger is not None and run_id is not None:
            ledger.record_gate_result(run_id, result)
            ledger.upsert_candidate(run_id, candidate, status="dropped")
            ledger.record_failure_case(
                run_id,
                FailureCase(
                    candidate_id=candidate.candidate_id,
                    stage="novelty",
                    reason=result.reason,
                ),
            )
        return result

    already_shipped = bool(verdict.get("already_shipped", True)) if isinstance(verdict, dict) else True
    reason = (
        str(verdict.get("reason", "No reason provided"))
        if isinstance(verdict, dict)
        else "Invalid verdict object"
    )
    confidence = float(verdict.get("confidence", 0.5)) if isinstance(verdict, dict) else 0.0
    elapsed = time.monotonic() - started

    if already_shipped:
        result = GateResult(
            gate_name="novelty",
            candidate_id=candidate.candidate_id,
            status=GateStatus.FAIL,
            score=0.0,
            reason=f"Dropped as already shipped upstream: {reason}",
            details={"evidence_hits": evidence_hits, "confidence": confidence},
            duration_sec=elapsed,
        )
        if ledger is not None and run_id is not None:
            ledger.record_gate_result(run_id, result)
            ledger.upsert_candidate(run_id, candidate, status="dropped_novelty")
            ledger.record_failure_case(
                run_id,
                FailureCase(
                    candidate_id=candidate.candidate_id,
                    stage="novelty",
                    reason=result.reason,
                    details=result.details,
                ),
            )
        logger.info("novelty_dropped", candidate_id=candidate.candidate_id, reason=reason)
        return result

    result = GateResult(
        gate_name="novelty",
        candidate_id=candidate.candidate_id,
        status=GateStatus.PASS,
        score=1.0,
        reason=reason,
        details={"evidence_hits": evidence_hits, "confidence": confidence},
        duration_sec=elapsed,
    )
    if ledger is not None and run_id is not None:
        ledger.record_gate_result(run_id, result)
        ledger.upsert_candidate(run_id, candidate, status="novelty_kept")
    logger.info("novelty_kept", candidate_id=candidate.candidate_id, title=candidate.title)
    return result
