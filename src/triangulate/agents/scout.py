"""Phase 2: Repo Scout agent proposing feature candidates anchored at extension points."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from triangulate.config import TriangulateConfig
from triangulate.llm.cache import LLMMessage
from triangulate.llm.client import LLMClient
from triangulate.llm.json_utils import parse_llm_json
from triangulate.logging_utils import get_logger
from triangulate.repo.intel import RepoIntel
from triangulate.schemas import BehaviourAxis, Candidate

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger

logger = get_logger(__name__)

_BUGFIX_ONLY_RE = re.compile(
    r"\b(bug\s*fix|regression|hotfix|crash\s+when|typo\s+in|fix\s+issue)\b",
    re.IGNORECASE,
)


class ScoutError(RuntimeError):
    """Raised when Repo Scout fails to propose valid feature candidates."""


def _is_bugfix_proposal(title: str, rationale: str) -> bool:
    combined = f"{title} {rationale}"
    return bool(_BUGFIX_ONLY_RE.search(combined))


def propose_candidates(
    llm: LLMClient,
    intel: RepoIntel,
    config: TriangulateConfig,
    *,
    run_id: str | None = None,
    ledger: RunLedger | None = None,
    target_count: int | None = None,
) -> list[Candidate]:
    """Propose 10-12+ feature candidates across configured behavioural axes."""
    requested = target_count or max(
        config.thresholds.min_candidates_from_scout,
        config.generation.n_tasks * config.generation.over_generation,
    )
    axes_list = ", ".join(axis.value for axis in config.generation.axes)

    system_msg = LLMMessage(
        role="system",
        content=(
            "You are Repo Scout for Triangulate. Propose NEW user-facing FEATURE additions "
            "(never bug fixes) anchored at real PUBLIC extension points of the repository.\n"
            "Do NOT target private/underscore internal modules or helpers (e.g. `._internal`).\n"
            "Return valid JSON ONLY as {\"candidates\": [...]} where each item has:\n"
            "- title: concise feature name\n"
            "- rationale: why this feature fits the architecture\n"
            "- extension_points: non-empty list of public extension symbols\n"
            f"- behaviour_axis: one of [{axes_list}]\n"
            "- source_symbols: list of relevant public symbols\n"
            "Ensure broad coverage across all listed behaviour axes."
        ),
    )
    user_msg = LLMMessage(
        role="user",
        content=(
            f"Repository: {intel.repo_name}\n"
            f"Pinned commit: {intel.base_commit}\n"
            f"Target candidate count: {requested}\n\n"
            f"{intel.summary_markdown}\n"
        ),
    )

    resp = llm.complete("scout", [system_msg, user_msg], response_format="json")
    try:
        parsed: Any = parse_llm_json(resp.content)
    except ValueError as exc:
        raise ScoutError(f"Scout output was not valid JSON: {exc}") from exc

    raw_items = parsed.get("candidates") if isinstance(parsed, dict) else parsed
    if not isinstance(raw_items, list):
        raise ScoutError("Scout JSON must contain a 'candidates' list.")

    candidates: list[Candidate] = []
    seen_titles: set[str] = set()
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        rationale = str(item.get("rationale", "")).strip()
        if not title or title.lower() in seen_titles:
            continue
        if _is_bugfix_proposal(title, rationale):
            logger.info("scout_dropped_bugfix_candidate", title=title)
            continue

        cand = Candidate.model_validate(
            {
                "candidate_id": str(item.get("candidate_id") or f"cand_{idx:02d}"),
                "repo": intel.repo_name,
                "base_commit": intel.base_commit,
                "title": title,
                "rationale": rationale,
                "extension_points": item.get("extension_points") or intel.extension_points[:1] or [intel.repo_name],
                "behaviour_axis": item.get("behaviour_axis", BehaviourAxis.NEW_PARAM_TYPE.value),
                "source_symbols": item.get("source_symbols") or [],
            }
        )
        seen_titles.add(title.lower())
        candidates.append(cand)
        if ledger is not None and run_id is not None:
            ledger.upsert_candidate(run_id, cand, status="proposed")

    if len(candidates) < config.thresholds.min_candidates_from_scout:
        raise ScoutError(
            f"Scout proposed only {len(candidates)} valid feature candidates; "
            f"minimum required is {config.thresholds.min_candidates_from_scout}."
        )

    logger.info("scout_proposed_candidates", count=len(candidates))
    return candidates
