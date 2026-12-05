# Architecture & Design Decisions Changelog

## 2026-12-05 — Phase 0: Scaffold & Harbor 0.25.0 Verification

1. **Python 3.12 via `uv` and strict dependency pinning**:
   - `harbor==0.25.0` requires Python `>=3.12`. Local host had Python 3.11 on PATH, so Python 3.12.13 was provisioned via `uv` and enforced in `pyproject.toml`, `Makefile`, and `Dockerfile`.
2. **Harbor 0.25.0 schema verified from package source**:
   - Inspected `harbor==0.25.0` wheel directly (`models/task/config.py`, `models/task/task.py`, `verifier/verifier.py`, `agents/nop.py`, `agents/oracle.py`, `cli/jobs.py`, `lint/task.py`).
   - Confirmed `schema_version = "1.4"`, `/logs/verifier/reward.txt` and `/logs/verifier/reward.json`, `harbor run -p ... -a nop|oracle`, and `harbor lint` rules (`docs/harbor_notes.md`).
3. **LLM Disk Cache Keying for Cross-Provider Replay**:
   - `llm/cache.py` keys prompt hashes on `(model, role, messages, temperature, max_tokens, seed, response_format)` rather than `provider`, while storing `provider` inside the cached payload metadata.
   - Rationale: Responses recorded under `anthropic` or `openai-compatible` can be deterministically replayed in `replay` mode without recomputing different hashes. `replay` fails closed with `ReplayCacheMissError` on any cache miss.
4. **No Hardcoded Model Strings**:
   - `RoleModelConfig.model` is mandatory (`...`) in Pydantic schemas and populated from `config/default.yaml` or `TRIANGULATE_ROLE_MODEL_<ROLE>` environment overrides.
5. **Top-level `adapters/` package**:
   - Kept `adapters/` at repository root as specified in the repo layout (`adapters/click.py`, `zod.py`, `jsoncpp.py`) and configured both `src/triangulate` and `adapters` in `pyproject.toml` so both install cleanly.
6. **Project Ownership & Author Metadata**:
   - All project metadata, documentation, and generated Harbor `[task].authors` default to `Nilesh Sahoo <nileshsahoo837@gmail.com>`.
