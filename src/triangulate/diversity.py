"""Phase 8: Behaviour fingerprint diversity selection and failure-case export."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from triangulate.agents.implementer import SolutionPatch
from triangulate.schemas import BehaviourFingerprint, Candidate, FailureCase, Spec

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger

_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{2,}")


def compute_behaviour_fingerprint(
    candidate: Candidate,
    spec: Spec,
    oracle_patch: SolutionPatch,
) -> BehaviourFingerprint:
    """Compute fingerprint across behaviour axis, clauses, changed files, symbols, and tokens."""
    keywords = sorted(
        {
            tok.lower()
            for tok in _TOKEN_RE.findall(f"{candidate.title} {spec.summary}")
        }
    )
    return BehaviourFingerprint(
        candidate_id=candidate.candidate_id,
        behaviour_axis=candidate.behaviour_axis,
        clauses_touched=[c.clause_id for c in spec.clauses],
        files_changed=sorted(set(oracle_patch.files_changed)),
        symbols_changed=sorted(set(candidate.source_symbols + candidate.extension_points)),
        keywords=keywords,
    )


def _jaccard_distance(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 0.0
    union = sa | sb
    return 1.0 - (len(sa & sb) / len(union))


def fingerprint_distance(a: BehaviourFingerprint, b: BehaviourFingerprint) -> float:
    """Compute substantive behavioural distance between two task fingerprints."""
    axis_dist = 2.0 if a.behaviour_axis != b.behaviour_axis else 0.0
    files_dist = _jaccard_distance(a.files_changed, b.files_changed)
    syms_dist = _jaccard_distance(a.symbols_changed, b.symbols_changed)
    kw_dist = _jaccard_distance(a.keywords, b.keywords)
    clause_dist = abs(len(a.clauses_touched) - len(b.clauses_touched)) * 0.1
    return axis_dist + files_dist + syms_dist + 0.5 * kw_dist + clause_dist


def select_diverse_survivors(
    survivors: list[tuple[Candidate, BehaviourFingerprint]],
    k: int = 5,
    *,
    run_id: str | None = None,
    ledger: RunLedger | None = None,
) -> tuple[list[Candidate], list[Candidate]]:
    """Greedily select k most behaviourally distinct survivors; return (selected, pruned)."""
    if k <= 0 or not survivors:
        return [], [c for c, _ in survivors]
    if len(survivors) <= k:
        return [c for c, _ in survivors], []

    ordered = sorted(survivors, key=lambda pair: pair[0].candidate_id)
    selected_pairs: list[tuple[Candidate, BehaviourFingerprint]] = [ordered[0]]
    remaining = ordered[1:]

    while len(selected_pairs) < k and remaining:
        best_idx = max(
            range(len(remaining)),
            key=lambda idx: min(
                fingerprint_distance(remaining[idx][1], sel_fp)
                for _, sel_fp in selected_pairs
            ),
        )
        selected_pairs.append(remaining.pop(best_idx))

    selected = [cand for cand, _ in selected_pairs]
    pruned = [cand for cand, _ in remaining]
    if ledger is not None and run_id is not None:
        for cand in pruned:
            ledger.upsert_candidate(run_id, cand, status="pruned_diversity")
            ledger.record_failure_case(
                run_id,
                FailureCase(
                    candidate_id=cand.candidate_id,
                    stage="diversity",
                    reason=(
                        f"Pruned during diversity selection (axis={cand.behaviour_axis.value}); "
                        f"kept {k} more diverse survivors."
                    ),
                ),
            )
    return selected, pruned


def export_failure_cases(
    failure_cases: list[FailureCase],
    output_path: Path,
) -> Path:
    """Write all failure cases to evidence/failure_cases.json."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [fc.model_dump(mode="json") for fc in failure_cases]
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8", newline="\n")
    return output_path
