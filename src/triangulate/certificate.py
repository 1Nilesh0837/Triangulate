"""Phase 7: Machine-checkable Validity Certificate builder and verifier."""

from __future__ import annotations

from pathlib import Path

from triangulate.schemas import Certificate


def write_certificate(certificate: Certificate, path: Path) -> Path:
    """Serialize Certificate to certificate.json."""
    raise NotImplementedError("Phase 7 (write_certificate) is not implemented yet.")
