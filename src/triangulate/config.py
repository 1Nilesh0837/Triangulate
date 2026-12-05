"""Configuration loading and validation for Triangulate."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from triangulate.schemas import BehaviourAxis

_FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_DEFAULT_CONFIG_PATH = Path("config/default.yaml")


class ConfigError(RuntimeError):
    """Raised when configuration cannot be loaded or fails validation."""


class LLMProvider(StrEnum):
    """Supported LLM execution providers selectable via TRIANGULATE_LLM_PROVIDER."""

    REPLAY = "replay"
    ANTHROPIC = "anthropic"
    OPENAI_COMPATIBLE = "openai-compatible"


class ProjectConfig(BaseModel):
    """Project ownership metadata."""

    name: str = Field(..., min_length=1)
    author: str = Field(..., min_length=1)
    author_email: str = Field(..., min_length=3)


class RepoConfig(BaseModel):
    """Target repository and pinned commit settings."""

    name: str = Field(..., min_length=1)
    url: str = Field(..., min_length=1)
    tag: str | None = None
    commit: str = Field(..., min_length=40, max_length=40)

    @field_validator("commit")
    @classmethod
    def _validate_commit_sha(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _FULL_SHA_RE.match(cleaned):
            raise ValueError(
                "Repository commit must be a full 40-character hexadecimal SHA; "
                f"got {value!r}."
            )
        return cleaned

    @property
    def short_sha(self) -> str:
        """Return 8-character prefix for tags and directory names."""
        return self.commit[:8]

    @property
    def is_full_sha(self) -> bool:
        """True when commit is a full 40-character SHA."""
        return bool(_FULL_SHA_RE.match(self.commit))


class GenerationConfig(BaseModel):
    """Candidate generation, over-generation, and determinism settings."""

    n_tasks: int = Field(..., ge=1, le=50)
    over_generation: int = Field(..., ge=1, le=10)
    seed: int = Field(..., ge=0)
    axes: list[BehaviourAxis] = Field(..., min_length=1)


class ThresholdsConfig(BaseModel):
    """Fail-closed validation gate thresholds."""

    min_candidates_from_scout: int = Field(..., ge=1)
    mutation_kill_min: float = Field(..., gt=0.0, le=1.0)
    flake_reruns: int = Field(..., ge=1)
    max_flakes: int = Field(..., ge=0)
    max_spec_amend_rounds: int = Field(..., ge=0)
    max_test_repair_rounds: int = Field(..., ge=0)
    nop_expected: float = 0.0
    oracle_expected: float = 1.0


class RoleModelConfig(BaseModel):
    """Model configuration for a single agent role (never hardcoded in Python)."""

    model: str = Field(..., min_length=1)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=1)
    seed: int | None = None
    prompt_style: str = Field(default="default", min_length=1)


class RolesConfig(BaseModel):
    """Per-role model specifications."""

    scout: RoleModelConfig
    spec_writer: RoleModelConfig
    test_writer: RoleModelConfig
    oracle: RoleModelConfig
    classifier: RoleModelConfig
    cheater: RoleModelConfig
    implementers: list[RoleModelConfig] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_implementers_diverse(self) -> RolesConfig:
        if len(self.implementers) < 3:
            raise ValueError(
                f"Blind triangulation requires at least 3 implementers; got {len(self.implementers)}."
            )
        return self

    def resolve_role(self, role: str) -> RoleModelConfig:
        """Look up RoleModelConfig by canonical role name or implementer_<i>."""
        named_roles: dict[str, RoleModelConfig] = {
            "scout": self.scout,
            "spec_writer": self.spec_writer,
            "test_writer": self.test_writer,
            "oracle": self.oracle,
            "classifier": self.classifier,
            "cheater": self.cheater,
        }
        if role in named_roles:
            return named_roles[role]
        if role.startswith("implementer_"):
            suffix = role.removeprefix("implementer_")
            if suffix.isdigit():
                idx = int(suffix) - 1
                if 0 <= idx < len(self.implementers):
                    return self.implementers[idx]
        raise ConfigError(f"Unknown LLM role: {role!r}")

    def declared_models(self) -> dict[str, Any]:
        """Return declared model mapping suitable for Certificate.models_declared."""
        return {
            "scout": self.scout.model,
            "spec_writer": self.spec_writer.model,
            "test_writer": self.test_writer.model,
            "oracle": self.oracle.model,
            "classifier": self.classifier.model,
            "cheater": self.cheater.model,
            "implementers": [
                {
                    "model": impl.model,
                    "temperature": impl.temperature,
                    "prompt_style": impl.prompt_style,
                    "seed": impl.seed,
                }
                for impl in self.implementers
            ],
        }


class LLMSettings(BaseModel):
    """LLM provider selection, disk cache, and per-role model configs."""

    provider: LLMProvider = LLMProvider.REPLAY
    cache_dir: Path = Path(".cache/llm")
    timeout_sec: float = Field(default=120.0, gt=0.0)
    max_retries: int = Field(default=2, ge=0)
    openai_base_url: str | None = None
    roles: RolesConfig


class PathsConfig(BaseModel):
    """Workspace, artifact output, and ledger paths."""

    workspace_dir: Path = Path(".work")
    out_dir: Path = Path("out")
    evidence_dir: Path = Path("evidence")
    ledger_path: Path = Path("evidence/ledger.sqlite3")
    manual_fixes_path: Path = Path("evidence/manual_fixes.md")


class DockerConfig(BaseModel):
    """CPU-only container execution defaults."""

    cpu_limit: float = Field(default=1.0, gt=0.0)
    memory_mb: int = Field(default=2048, ge=256)
    build_timeout_sec: float = Field(default=600.0, gt=0.0)
    verifier_timeout_sec: float = Field(default=300.0, gt=0.0)
    agent_timeout_sec: float = Field(default=300.0, gt=0.0)
    network_mode: str = Field(default="no-network", min_length=1)


class TriangulateConfig(BaseModel):
    """Root validated configuration for Triangulate."""

    project: ProjectConfig
    repo: RepoConfig
    generation: GenerationConfig
    thresholds: ThresholdsConfig
    llm: LLMSettings
    paths: PathsConfig
    docker: DockerConfig


def _deep_merge(base: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, value in updates.items():
        if value is None:
            continue
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


def _find_default_config() -> Path:
    cwd_candidate = Path.cwd() / _DEFAULT_CONFIG_PATH
    if cwd_candidate.is_file():
        return cwd_candidate
    repo_root_candidate = Path(__file__).resolve().parents[2] / _DEFAULT_CONFIG_PATH
    if repo_root_candidate.is_file():
        return repo_root_candidate
    raise ConfigError(
        f"Default configuration file not found at {cwd_candidate} or {repo_root_candidate}."
    )


def _find_dotenv_file(dotenv_path: Path | None = None) -> Path | None:
    if dotenv_path is not None:
        return dotenv_path if dotenv_path.is_file() else None
    cwd_candidate = Path.cwd() / ".env"
    if cwd_candidate.is_file():
        return cwd_candidate
    repo_root_candidate = Path(__file__).resolve().parents[2] / ".env"
    if repo_root_candidate.is_file():
        return repo_root_candidate
    return None


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        parsed[key] = val
    return parsed


def load_runtime_env(dotenv_path: Path | None = None) -> dict[str, str]:
    """Load process environment overlaid onto workspace `.env` (os.environ takes precedence)."""
    resolved_dotenv = _find_dotenv_file(dotenv_path)
    merged: dict[str, str] = {}
    if resolved_dotenv is not None:
        merged.update(_parse_dotenv_file(resolved_dotenv))
    merged.update(os.environ)
    return merged


def _apply_env_overrides(raw: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    llm_raw = raw.setdefault("llm", {})
    if provider := env.get("TRIANGULATE_LLM_PROVIDER"):
        llm_raw["provider"] = provider.strip().lower()
    if cache_dir := env.get("TRIANGULATE_LLM_CACHE_DIR"):
        llm_raw["cache_dir"] = cache_dir.strip()
    if openai_base_url := env.get("OPENAI_BASE_URL"):
        llm_raw["openai_base_url"] = openai_base_url.strip()

    roles_raw = llm_raw.setdefault("roles", {})
    for role_name in ("scout", "spec_writer", "test_writer", "oracle", "classifier", "cheater"):
        env_key = f"TRIANGULATE_ROLE_MODEL_{role_name.upper()}"
        if model_override := env.get(env_key):
            role_cfg = roles_raw.setdefault(role_name, {})
            if isinstance(role_cfg, dict):
                role_cfg["model"] = model_override.strip()

    implementers_raw = roles_raw.get("implementers")
    if isinstance(implementers_raw, list):
        for idx, impl in enumerate(implementers_raw, start=1):
            env_key = f"TRIANGULATE_ROLE_MODEL_IMPLEMENTER_{idx}"
            if (model_override := env.get(env_key)) and isinstance(impl, dict):
                impl["model"] = model_override.strip()

    return raw


def load_config(
    config_path: Path | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> TriangulateConfig:
    """Load, merge environment/CLI overrides, and validate Triangulate configuration."""
    resolved_path = config_path if config_path is not None else _find_default_config()
    if not resolved_path.is_file():
        raise ConfigError(f"Config file not found: {resolved_path}")

    try:
        parsed = yaml.safe_load(resolved_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {resolved_path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ConfigError(f"Config file {resolved_path} must contain a top-level mapping.")

    active_env = load_runtime_env() if env is None else env
    merged = _apply_env_overrides(parsed, active_env)
    if overrides:
        merged = _deep_merge(merged, overrides)

    try:
        return TriangulateConfig.model_validate(merged)
    except Exception as exc:
        raise ConfigError(f"Configuration validation failed: {exc}") from exc
