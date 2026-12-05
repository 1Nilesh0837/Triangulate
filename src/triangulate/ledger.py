"""SQLite run ledger persisting builds, candidates, gates, failure cases, and certificates."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from triangulate.schemas import (
    Candidate,
    Certificate,
    FailureCase,
    GateResult,
    RunRecord,
    SuiteBuildRecord,
    utc_now,
)

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    repo_name TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    n_tasks INTEGER NOT NULL,
    seed INTEGER NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    config_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS suite_builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    repo_name TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    passed INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    skipped INTEGER NOT NULL,
    xfailed INTEGER NOT NULL,
    errors INTEGER NOT NULL,
    duration_sec REAL NOT NULL,
    python_version TEXT NOT NULL,
    pip_freeze_hash TEXT NOT NULL,
    image_id TEXT,
    working_tree_clean INTEGER NOT NULL,
    is_green INTEGER NOT NULL,
    mode TEXT NOT NULL,
    certifiable INTEGER NOT NULL,
    report_path TEXT,
    log_path TEXT,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidates (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    title TEXT NOT NULL,
    behaviour_axis TEXT NOT NULL,
    status TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    PRIMARY KEY (run_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS gate_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    gate_name TEXT NOT NULL,
    status TEXT NOT NULL,
    score REAL,
    reason TEXT NOT NULL,
    details_json TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS failure_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    reason TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS certificates (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    task_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    certificate_json TEXT NOT NULL,
    PRIMARY KEY (run_id, task_id)
);
"""


class RunLedger:
    """SQLite-backed audit ledger for Triangulate runs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def __enter__(self) -> RunLedger:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def create_run(self, record: RunRecord, *, config_json: str) -> None:
        """Insert a new run row."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, repo_name, base_commit, n_tasks, seed,
                    provider, status, config_json, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.repo_name,
                    record.base_commit,
                    record.n_tasks,
                    record.seed,
                    record.provider,
                    record.status,
                    config_json,
                    record.started_at.isoformat(),
                    record.finished_at.isoformat() if record.finished_at else None,
                ),
            )

    def finish_run(self, run_id: str, *, status: str) -> None:
        """Update run status and finished_at timestamp."""
        with self._conn:
            self._conn.execute(
                "UPDATE runs SET status = ?, finished_at = ? WHERE run_id = ?",
                (status, utc_now().isoformat(), run_id),
            )

    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a run record by ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        return RunRecord(
            run_id=str(row["run_id"]),
            repo_name=str(row["repo_name"]),
            base_commit=str(row["base_commit"]),
            n_tasks=int(row["n_tasks"]),
            seed=int(row["seed"]),
            provider=str(row["provider"]),
            status=str(row["status"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    def get_latest_run_id(self) -> str | None:
        """Return the most recently created run_id in the ledger, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return str(row["run_id"]) if row is not None else None

    def record_suite_build(self, build: SuiteBuildRecord) -> int:
        """Record baseline pinned repository test suite execution."""
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO suite_builds (
                    run_id, repo_name, base_commit, passed, failed, skipped, xfailed,
                    errors, duration_sec, python_version, pip_freeze_hash, image_id,
                    working_tree_clean, is_green, mode, certifiable, report_path,
                    log_path, record_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    build.run_id,
                    build.repo_name,
                    build.base_commit,
                    build.passed,
                    build.failed,
                    build.skipped,
                    build.xfailed,
                    build.errors,
                    build.duration_sec,
                    build.python_version,
                    build.pip_freeze_hash,
                    build.image_id,
                    1 if build.working_tree_clean else 0,
                    1 if build.is_green else 0,
                    build.mode,
                    1 if build.certifiable else 0,
                    build.report_path,
                    build.log_path,
                    build.model_dump_json(),
                    build.created_at.isoformat(),
                ),
            )
        return int(cursor.lastrowid or 0)

    def get_suite_builds(self, run_id: str) -> list[SuiteBuildRecord]:
        """Return all suite builds associated with a run."""
        rows = self._conn.execute(
            "SELECT record_json FROM suite_builds WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ).fetchall()
        return [
            SuiteBuildRecord.model_validate_json(str(row["record_json"]))
            for row in rows
        ]

    def upsert_candidate(self, run_id: str, candidate: Candidate, *, status: str) -> None:
        """Insert or update a candidate row."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO candidates (
                    run_id, candidate_id, title, behaviour_axis, status, candidate_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, candidate_id) DO UPDATE SET
                    title = excluded.title,
                    behaviour_axis = excluded.behaviour_axis,
                    status = excluded.status,
                    candidate_json = excluded.candidate_json
                """,
                (
                    run_id,
                    candidate.candidate_id,
                    candidate.title,
                    candidate.behaviour_axis.value,
                    status,
                    candidate.model_dump_json(),
                ),
            )

    def record_gate_result(self, run_id: str, result: GateResult) -> int:
        """Insert a gate execution result."""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO gate_results (
                    run_id, candidate_id, gate_name, status, score,
                    reason, details_json, duration_sec, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    result.candidate_id,
                    result.gate_name,
                    result.status.value,
                    result.score,
                    result.reason,
                    json.dumps(result.details, sort_keys=True),
                    result.duration_sec,
                    result.timestamp.isoformat(),
                ),
            )
        return int(cursor.lastrowid or 0)

    def record_failure_case(self, run_id: str, failure: FailureCase) -> int:
        """Log a rejected candidate as a failure case."""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO failure_cases (
                    run_id, candidate_id, stage, reason, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    failure.candidate_id,
                    failure.stage,
                    failure.reason,
                    json.dumps(failure.details, sort_keys=True),
                    failure.created_at.isoformat(),
                ),
            )
        return int(cursor.lastrowid or 0)

    def list_failure_cases(self, run_id: str) -> list[FailureCase]:
        """List all logged failure cases for a run."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM failure_cases WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        cases: list[FailureCase] = []
        for row in rows:
            details_raw: Any = json.loads(str(row["details_json"]))
            cases.append(
                FailureCase(
                    candidate_id=str(row["candidate_id"]),
                    stage=str(row["stage"]),
                    reason=str(row["reason"]),
                    details=details_raw if isinstance(details_raw, dict) else {},
                    created_at=row["created_at"],
                )
            )
        return cases

    def record_certificate(
        self, run_id: str, candidate_id: str, certificate: Certificate
    ) -> None:
        """Persist a task Validity Certificate."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO certificates (
                    run_id, task_id, candidate_id, certificate_json
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id, task_id) DO UPDATE SET
                    candidate_id = excluded.candidate_id,
                    certificate_json = excluded.certificate_json
                """,
                (
                    run_id,
                    certificate.task_id,
                    candidate_id,
                    certificate.model_dump_json(),
                ),
            )

    def list_certificates(self, run_id: str) -> list[Certificate]:
        """List all certificates emitted during a run."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT certificate_json FROM certificates WHERE run_id = ? ORDER BY task_id ASC",
                (run_id,),
            ).fetchall()
        return [Certificate.model_validate_json(str(row["certificate_json"])) for row in rows]

    def list_candidates(self, run_id: str) -> list[tuple[Candidate, str]]:
        """List all (Candidate, status) pairs stored for a run."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT candidate_json, status FROM candidates WHERE run_id = ? ORDER BY candidate_id ASC",
                (run_id,),
            ).fetchall()
        return [
            (Candidate.model_validate_json(str(row["candidate_json"])), str(row["status"]))
            for row in rows
        ]

    def get_gate_result(
        self, run_id: str, candidate_id: str, gate_name: str
    ) -> GateResult | None:
        """Fetch latest GateResult for (run_id, candidate_id, gate_name) for resume support."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM gate_results
                WHERE run_id = ? AND candidate_id = ? AND gate_name = ?
                ORDER BY id DESC LIMIT 1
                """,
                (run_id, candidate_id, gate_name),
            ).fetchone()
        if row is None:
            return None
        details_raw: Any = json.loads(str(row["details_json"]))
        return GateResult(
            gate_name=str(row["gate_name"]),
            candidate_id=str(row["candidate_id"]),
            status=row["status"],
            score=float(row["score"]) if row["score"] is not None else None,
            reason=str(row["reason"]),
            details=details_raw if isinstance(details_raw, dict) else {},
            duration_sec=float(row["duration_sec"]),
            timestamp=row["created_at"],
        )
