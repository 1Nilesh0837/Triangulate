# Harbor 0.25.x Notes (Verified from `harbor==0.25.0` Package Source)

Verified directly against the `harbor==0.25.0` distribution (`requires-python >= 3.12`).

## 1. Task Directory Layout (`harbor/models/task/paths.py`, `harbor/models/task/task.py`)

Single-step Harbor task directory:

```text
task_XX/
├── instruction.md          # Task prompt shown to the agent (canaries stripped before delivery)
├── task.toml               # TaskConfig parsed via tomllib -> TaskConfig.model_validate_toml
├── environment/
│   └── Dockerfile          # Or docker-compose.yaml (required unless environment.docker_image is set)
├── solution/
│   └── solve.sh            # Executed inside container at /solution/solve.sh by OracleAgent
└── tests/
    ├── test.sh             # Executed inside container at /tests/test.sh by Verifier
    └── test_*.py           # Pytest suite invoked by test.sh
```

Notes from `Task.is_valid_dir`:
- `task.toml`, `instruction.md` (non-empty after stripping canary comment lines), `environment/` (or `environment.docker_image`), and `tests/test.sh` (when verification is enabled) are required.
- Scripts are discovered in priority order `.sh > .bat` on Linux (`task_os = "linux"`).

## 2. `task.toml` Schema (`harbor/models/task/config.py`)

- Top-level version field: `schema_version = "1.4"` (legacy `version` key is automatically mapped to `schema_version`).
- `[task]` (optional `PackageInfo`): `name` (`org/name` format), `version`, `description`, `authors` (`[{name, email}]`), `keywords`.
- `[metadata]`: arbitrary dict.
- `[verifier]`: `timeout_sec` (default `600.0`), `env`, `user`, `environment_mode` (`"shared"` or `"separate"`), `network_mode` (`"public"`, `"no-network"`, `"allowlist"`), `allowed_hosts`.
- `[agent]`: `timeout_sec`, `user`, `network_mode`, `allowed_hosts`.
- `[environment]`: `build_timeout_sec` (default `600.0`), `docker_image`, `os` (`"linux"` / `"windows"`), `cpus`, `memory_mb`, `storage_mb`, `network_mode`, `env`, `workdir`.
- `[solution]`: `env` dict.

## 3. Verifier & Rewards (`harbor/verifier/verifier.py`, `harbor/models/trial/paths.py`)

Container paths (`EnvironmentPaths`):
- `/logs/agent/` (mounted from `<trial_dir>/agent/`)
- `/logs/verifier/` (mounted from `<trial_dir>/verifier/`)
- `/logs/artifacts/` (mounted from `<trial_dir>/artifacts/`)
- `/solution/` (copied by `OracleAgent` before running `solve.sh`)
- `/tests/` (copied by `Verifier` after agent execution finishes, unless `skip_tests_upload=True`)

Reward files checked by `Verifier.verify()` after `tests/test.sh` executes:
1. `/logs/verifier/reward.json` (flat JSON dict of finite numbers, e.g. `{"reward": 1.0}`, checked first if present)
2. `/logs/verifier/reward.txt` (plain text finite float/int, e.g. `1` or `0` or `1.0`, parsed into `{"reward": value}`)

Stale reward files are removed before `tests/test.sh` executes.

## 4. Built-in Baseline Agents (`harbor/agents/nop.py`, `harbor/agents/oracle.py`)

- `nop` (`AgentName.NOP = "nop"`): `setup` and `run` are complete no-ops. Leaves workspace untouched; verifier runs afterward and must emit reward `0.0`.
- `oracle` (`AgentName.ORACLE = "oracle"`): uploads `solution/` to `/solution`, runs `chmod +x` if needed, executes `/solution/solve.sh` redirecting output to `/logs/agent/oracle.txt` with `solution.env` and `DEBIAN_FRONTEND=noninteractive`. Verifier runs afterward and must emit reward `1.0`.

## 5. CLI Invocations (`harbor/cli/main.py`, `harbor/cli/jobs.py`, `harbor/cli/trials.py`, `harbor/cli/lint.py`)

- Job run (alias for `harbor job start`):
  - `harbor run -p <task_dir> -a nop --job-name <job_name> -o <jobs_dir> -k 1 -y`
  - `harbor run -p <task_dir> -a oracle --job-name <job_name> -o <jobs_dir> -k 1 -y`
  - Flake reruns: `-k <K>` (or K sequential/concurrent attempts via `--n-attempts`).
- Single trial command:
  - `harbor trial start -p <task_dir> -a <nop|oracle> --trials-dir <dir> --trial-name <name>`
- Static task linter:
  - `harbor lint <task_dir> --json`
- Outputs on host:
  - Job summary: `<jobs_dir>/<job_name>/result.json` (`JobResult`: `stats`, `trial_results`)
  - Trial result: `<trial_dir>/result.json` (`TrialResult`: `verifier_result.rewards`, `exception_info`)
  - Verifier reward: `<trial_dir>/verifier/reward.txt` or `reward.json`, stdout in `verifier/test-stdout.txt`.

## 6. Important Harbor 0.25.0 Lint Observations (`harbor/lint/task.py`, `harbor/lint/models.py`)

- `harbor lint` enables `SHARED_VERIFIER` by default, which flags `verifier.environment_mode = "shared"` unless configured as `"separate"` or ignored in `[metadata.harbor.lint]`.
- Because coding-benchmark tasks grade modifications the agent made inside `/app` inside the container, either:
  - `verifier.environment_mode = "shared"` (default when omitted in Harbor) runs `/tests/test.sh` directly against the agent's modified `/app` container (requiring explicit lint ignore if running strict `harbor lint`, OR artifact export if using `separate` mode),
  - Or `separate` mode snapshots the repository patch/files as declared `artifacts` and verifies them in a clean container (even stronger test isolation!).
- `VERIFIER_RUNTIME_INSTALL` and `UNPINNED_PYTHON_DEPENDENCY` warn if `test.sh` installs `pytest` at runtime or omits `==` pinned versions in `Dockerfile`/`test.sh`; baking pinned `pytest` into the environment image (or verifier image) avoids both network downloads at verify time and unpinned dependencies.
