"""Stub adapter for open-source-parsers/jsoncpp (C++, CMake + ctest)."""

from __future__ import annotations

from adapters.base import AdapterSpec, RepoAdapter


class JsonCppAdapter(RepoAdapter):
    """Documented stub adapter for CMake/ctest C++ repositories."""

    _SPEC = AdapterSpec(
        name="jsoncpp",
        language="cpp",
        default_url="https://github.com/open-source-parsers/jsoncpp.git",
        test_command="cmake -B build && cmake --build build && ctest --test-dir build --output-on-failure",
        dockerfile_base="debian:bookworm-slim",
    )

    @property
    def spec(self) -> AdapterSpec:
        return self._SPEC

    def parse_test_summary(self, stdout: str) -> dict[str, int]:
        raise NotImplementedError(
            "JsonCppAdapter is a documented stub; only ClickAdapter runs end-to-end."
        )
