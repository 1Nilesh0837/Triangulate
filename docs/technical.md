# Triangulate — Technical Documentation

> Living technical reference expanded across phases and finalized in Phase 10.

## Overview
Triangulate is an Eval Assurance coding-task factory that produces Harbor 0.25.x feature-development benchmark tasks from a pinned open-source repository commit, issuing a machine-checkable `certificate.json` and static HTML dashboard for every shipped task.

## Architecture (Planned Pipeline)
1. **Pin & Build** (`repo/pin.py`): Clone target repo at full 40-character SHA, run baseline tests inside CPU-only Docker, and verify green suite.
2. **Repo Intelligence & Scout** (`repo/intel.py`, `agents/scout.py`): Extract tree-sitter symbol graph + `coverage.py` map and propose new feature candidates across six behavioural axes.
3. **Novelty Gate** (`gates/novelty.py`): Check upstream `HEAD`, tags, and changelog; drop features already shipped upstream.
4. **Spec Writer** (`agents/spec_writer.py`): Produce `instruction.md` with numbered clauses `R1..Rn` describing observable behaviour only; reject internal-symbol or solution leaks.
5. **Blind Triangulation Build** (`agents/sandbox.py`, `agents/test_writer.py`, `agents/implementer.py`): Isolated per-role workspaces ensure Test Writer, Oracle, and `N=3` diversified Implementers only see `instruction.md` and the pinned repository.
6. **Triangulation Gate** (`gates/triangulate.py`): Run all tests against Oracle and `N=3` implementations; classify and resolve disagreements (max 2 spec amendment rounds) or discard.
7. **Hardening Gates** (`gates/mutation.py`, `gates/twins.py`, `gates/cheater.py`): AST/mutmut mutation testing on oracle diff (`>=90%` killed), seeded Hypothesis twin tests, and cheater-probe rejection.
8. **Harbor Gate & Flake Check** (`gates/harbor_gate.py`, `gates/flake.py`): Package in Harbor 0.25.x layout, verify `nop == 0.0`, `oracle == 1.0`, `0/K` flakes, and emit `certificate.json`.
9. **Diversity Selection & Static Report** (`diversity.py`, `report/`): Over-generate (`3x`), select 5 substantively distinct survivors by behaviour fingerprint, and render a zero-server Jinja2 static HTML report.

## Tools & Providers Declared (Phase 0 Baseline)
- **Runtime**: Python 3.12, Pydantic v2, Typer, structlog, SQLite (WAL mode), Jinja2, Harbor `0.25.0`.
- **LLM Abstraction (`src/triangulate/llm/client.py`)**:
  - `replay` (default safe offline mode, reads `.cache/llm/<sha256>.json`)
  - `anthropic` (Anthropic Messages API via `httpx`)
  - `openai-compatible` (OpenAI Chat Completions API / local Ollama via `OPENAI_BASE_URL`)
- **Code Quality**: `ruff`, `mypy` (strict), `pytest`.
- **Known Environment Notes (Phase 0)**:
  - Host environment currently has `uv 0.11.1`, Python 3.12.13 (managed by `uv`), and Git; Docker Desktop and GNU `make` are required for Phase 1 Docker execution and Phase 10 `make setup && make demo`.
