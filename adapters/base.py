"""Abstract repository adapter interface for multi-language task factories."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class AdapterSpec:
    """Static metadata describing how a target repo builds and runs tests."""

    name: str
    language: str
    default_url: str
    test_command: str
    dockerfile_base: str


class RepoAdapter(ABC):
    """Contract every repository adapter implements."""

    @property
    @abstractmethod
    def spec(self) -> AdapterSpec:
        """Return static adapter configuration."""

    @abstractmethod
    def parse_test_summary(self, stdout: str) -> dict[str, int]:
        """Parse passed/skipped/xfailed/failed counts from test runner output."""
