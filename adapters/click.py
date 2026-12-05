"""Adapter for pallets/click (Python, pytest)."""

from __future__ import annotations

import re

from adapters.base import AdapterSpec, RepoAdapter


class ClickAdapter(RepoAdapter):
    """End-to-end Python/pytest adapter for pallets/click."""

    _SPEC = AdapterSpec(
        name="click",
        language="python",
        default_url="https://github.com/pallets/click.git",
        test_command="pytest -q",
        dockerfile_base="python:3.12-slim",
    )

    @property
    def spec(self) -> AdapterSpec:
        return self._SPEC

    def parse_test_summary(self, stdout: str) -> dict[str, int]:
        counts = {"passed": 0, "skipped": 0, "xfailed": 0, "failed": 0}
        for key in counts:
            match = re.search(rf"(\d+)\s+{key}", stdout)
            if match:
                counts[key] = int(match.group(1))
        return counts
