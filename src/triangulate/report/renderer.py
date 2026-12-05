"""Phase 9: Render self-contained static HTML dashboard with zero server dependencies."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from triangulate.config import TriangulateConfig
from triangulate.ledger import RunLedger
from triangulate.schemas import Certificate, utc_now

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


@dataclass(frozen=True)
class TaskReportRow:
    """View-model entry pairing Certificate with candidate metadata and relative links."""

    cert: Certificate
    title: str
    axis: str
    cert_json: str
    out_rel: str
    evidence_rel: str


def _rel_href(target: Path, from_dir: Path) -> str:
    return Path(os.path.relpath(target.resolve(), start=from_dir.resolve())).as_posix()


def render_static_report(
    run_id: str,
    output_path: Path,
    *,
    config: TriangulateConfig,
    ledger: RunLedger,
) -> Path:
    """Render static HTML dashboard opening cleanly via file:// with no server or network."""
    run_rec = ledger.get_run(run_id)
    if run_rec is None:
        raise ValueError(f"Run {run_id!r} not found in SQLite ledger {ledger.db_path}")

    builds = ledger.get_suite_builds(run_id)
    suite_build = builds[-1] if builds else None
    candidates = ledger.list_candidates(run_id)
    certificates = ledger.list_certificates(run_id)
    failure_cases = ledger.list_failure_cases(run_id)

    cand_by_id = {c.candidate_id: c for c, _ in candidates}
    cert_candidate_map: dict[str, str] = {}
    with ledger._lock:
        rows = ledger._conn.execute(
            "SELECT task_id, candidate_id FROM certificates WHERE run_id = ?",
            (run_id,),
        ).fetchall()
    for row in rows:
        cert_candidate_map[str(row["task_id"])] = str(row["candidate_id"])

    report_dir = output_path.resolve().parent
    report_dir.mkdir(parents=True, exist_ok=True)

    task_rows: list[TaskReportRow] = []
    for cert in certificates:
        cid = cert_candidate_map.get(cert.task_id, cert.task_id)
        cand = cand_by_id.get(cid)
        title = cand.title if cand else cert.task_id
        axis = cand.behaviour_axis.value if cand else "unknown"
        task_rows.append(
            TaskReportRow(
                cert=cert,
                title=title,
                axis=axis,
                cert_json=cert.model_dump_json(indent=2),
                out_rel=_rel_href(config.paths.out_dir / cert.task_id, report_dir),
                evidence_rel=_rel_href(config.paths.evidence_dir / cid, report_dir),
            )
        )

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "j2"]),
    )
    template = env.get_template("dashboard.html.j2")
    html = template.render(
        author=config.project.author,
        run=run_rec,
        suite_build=suite_build,
        candidates=candidates,
        certificates=certificates,
        task_rows=task_rows,
        failure_cases=failure_cases,
        generated_at=utc_now().isoformat(),
    )
    output_path.write_text(html, encoding="utf-8", newline="\n")
    return output_path
