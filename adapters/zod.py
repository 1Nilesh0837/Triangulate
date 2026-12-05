"""Stub adapter for colinhacks/zod (TypeScript, vitest)."""

from __future__ import annotations

from adapters.base import AdapterSpec, RepoAdapter


class ZodAdapter(RepoAdapter):
    """Documented stub adapter for TypeScript/vitest repositories."""

    _SPEC = AdapterSpec(
        name="zod",
        language="typescript",
        default_url="https://github.com/colinhacks/zod.git",
        test_command="pnpm test -- --run",
        dockerfile_base="node:22-slim",
    )

    @property
    def spec(self) -> AdapterSpec:
        return self._SPEC

    def parse_test_summary(self, stdout: str) -> dict[str, int]:
        raise NotImplementedError(
            "ZodAdapter is a documented stub; only ClickAdapter runs end-to-end."
        )
