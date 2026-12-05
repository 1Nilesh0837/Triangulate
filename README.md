# Triangulate

> **Eval Assurance coding-task factory** by Nilesh Sahoo (`https://github.com/1Nilesh0837/Triangulate`)

Triangulate manufactures Harbor 0.25.x feature-development benchmark tasks from a pinned open-source repository commit and issues a machine-checkable `certificate.json` plus a static HTML report for every shipped task.

## Core Mechanism: Blind Triangulation
- **Spec Writer**, **Test Writer**, **Oracle**, and **N=3 Implementers** run in isolated workspaces containing only `instruction.md` (numbered requirements `R1..Rn`) and the pinned repository.
- Independent solution disagreement exposes ambiguous specs; mutation testing (`>=90%` killed), seeded Hypothesis twin tests, a cheater probe, and Harbor `nop`/`oracle` + `K`-rerun flake checks gate every task.

## Quick Setup (Python 3.12 + `uv`)

```bash
make setup
triangulate --help
```

Or inside CPU-only Docker:

```bash
docker build -t triangulate:latest .
docker run --rm triangulate:latest --help
```

## Run Pipeline

```bash
triangulate run --repo click --commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 --tasks 5
```

## Configuration & LLM Providers
Select the LLM provider via `TRIANGULATE_LLM_PROVIDER` (or in `config/default.yaml`):
- `replay` (default): deterministic offline replay from `.cache/llm/` keyed by canonical prompt hash.
- `anthropic`: Anthropic Messages API (`ANTHROPIC_API_KEY`).
- `openai-compatible`: OpenAI Chat Completions API or local Ollama (`OPENAI_BASE_URL`, `OPENAI_API_KEY`).

Every LLM call is cached to disk, and all role-specific model names are loaded from `config/default.yaml`.
