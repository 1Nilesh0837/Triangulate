"""Phase 7: Machine-checkable Validity Certificate builder and verifier."""

from __future__ import annotations

from pathlib import Path

from triangulate.schemas import Certificate, SuiteBuildRecord


def require_certifiable_suite(build_record: SuiteBuildRecord) -> None:
    """Refuse certification if the baseline suite did not pass in Docker mode."""
    build_record.ensure_certifiable()


def write_certificate(
    certificate: Certificate,
    path: Path,
    *,
    build_record: SuiteBuildRecord | None = None,
) -> Path:
    """Serialize Certificate to certificate.json after verifying certifiable Docker provenance."""
    if build_record is not None:
        require_certifiable_suite(build_record)
    raise NotImplementedError("Phase 7 (write_certificate) is not implemented yet.")
