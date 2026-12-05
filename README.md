# Triangulate

> **Eval Assurance coding-task factory** by Nilesh Sahoo  
> GitHub: `https://github.com/1Nilesh0837/Triangulate`

Triangulate manufactures Harbor 0.25.x feature-development tasks from a pinned open-source repository commit (`pallets/click` tag `8.5.1`, `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) and issues a machine-checkable `certificate.json` plus a self-contained static HTML report for every shipped task.

## One-Command Setup & Run

### Option 1: Dockerized (Recommended for Judges)
```bash
docker build -t triangulate:latest .
docker run --rm -e TRIANGULATE_LLM_PROVIDER=anthropic -e ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v $(pwd)/out:/workspace/out \
  -v $(pwd)/evidence:/workspace/evidence \
  triangulate:latest run --repo click --commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 --tasks 5
```

### Option 2: Linux / macOS (`make`)
```bash
make setup
make demo
```

### Option 3: Windows PowerShell (`uv` + `scripts/demo.ps1`)
```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
.\scripts\demo.ps1
```

## CLI Commands
- `triangulate run --repo click --commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 --tasks 5 [--workers 2] [--resume-run <run_id>] [--local-dev]`
- `triangulate validate out/task_01`
- `triangulate report [--run-id <run_id>] [--output evidence/report/index.html]`
- `triangulate clean [--all]`

## Configuration & LLM Providers
Configure via `.env` (see `.env.example`) and `config/default.yaml`:
- `TRIANGULATE_LLM_PROVIDER=replay` (default deterministic disk cache under `.cache/llm/`)
- `TRIANGULATE_LLM_PROVIDER=anthropic` (`ANTHROPIC_API_KEY`)
- `TRIANGULATE_LLM_PROVIDER=openai-compatible` (`OPENAI_BASE_URL`, `OPENAI_API_KEY`; works with local Ollama `http://localhost:11434/v1`)

All outputs land under `out/task_01..task_05/` and `evidence/`, with the static dashboard at `evidence/report/index.html` (open directly via `file://`, no web server needed).

See [docs/harbor_notes.md](docs/harbor_notes.md), [docs/technical.md](docs/technical.md), and [docs/decisions.md](docs/decisions.md) for architecture and Harbor 0.25.0 details.
