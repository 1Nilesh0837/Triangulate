"""Phase 1: Clone target repo at full 40-char SHA, build/test in Docker (or --local-dev), and record suite."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from triangulate.config import TriangulateConfig
from triangulate.logging_utils import get_logger
from triangulate.repo.runner import (
    CommandError,
    CommandResult,
    RunnerFn,
    docker_available,
    docker_mount_arg,
    run_command,
)
from triangulate.schemas import SuiteBuildRecord

if TYPE_CHECKING:
    from triangulate.ledger import RunLedger

logger = get_logger(__name__)

_EXPECTED_BASELINES: dict[tuple[str, str], tuple[int, int, int]] = {
    ("click", "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"): (2434, 24, 1),
}


class PinBuildError(RuntimeError):
    """Raised when repository pinning, image build, or baseline test execution fails."""


class DockerUnavailableError(PinBuildError):
    """Raised when Docker daemon is unavailable and --local-dev was not requested."""


class ParsedSuiteReport(BaseModel):
    """Parsed test runner counts prior to building SuiteBuildRecord."""

    passed: int = Field(..., ge=0)
    failed: int = Field(..., ge=0)
    skipped: int = Field(..., ge=0)
    xfailed: int = Field(..., ge=0)
    errors: int = Field(..., ge=0)
    duration_sec: float = Field(..., ge=0.0)
    exitcode: int


def parse_pytest_json_report(report_path: Path) -> ParsedSuiteReport:
    """Parse a pytest-json-report JSON file into structured counts."""
    if not report_path.is_file():
        raise PinBuildError(f"Pytest JSON report not found at {report_path}")
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PinBuildError(f"Failed to parse pytest JSON report {report_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise PinBuildError(f"Unexpected JSON report structure in {report_path}")

    summary = data.get("summary")
    if not isinstance(summary, dict):
        raise PinBuildError(f"Pytest JSON report {report_path} is missing 'summary'.")

    passed = int(summary.get("passed", 0))
    failed = int(summary.get("failed", 0))
    skipped = int(summary.get("skipped", 0))
    xfailed = int(summary.get("xfailed", 0))
    errors = int(summary.get("error", 0))
    duration_sec = float(data.get("duration", 0.0))
    exitcode = int(data.get("exitcode", 0))

    collectors = data.get("collectors", [])
    if isinstance(collectors, list):
        collector_errors = sum(
            1
            for item in collectors
            if isinstance(item, dict) and item.get("outcome") == "failed"
        )
        errors = max(errors, collector_errors)

    if exitcode != 0 and failed == 0 and errors == 0:
        errors = 1

    return ParsedSuiteReport(
        passed=passed,
        failed=failed,
        skipped=skipped,
        xfailed=xfailed,
        errors=errors,
        duration_sec=max(0.0, duration_sec),
        exitcode=exitcode,
    )


def parse_junit_xml_report(xml_path: Path) -> ParsedSuiteReport:
    """Parse a JUnit XML report as a secondary/fallback test summary parser."""
    if not xml_path.is_file():
        raise PinBuildError(f"JUnit XML report not found at {xml_path}")
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        raise PinBuildError(f"Failed to parse JUnit XML {xml_path}: {exc}") from exc

    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not suites:
        raise PinBuildError(f"No <testsuite> elements found in {xml_path}")

    total_tests = 0
    failed = 0
    errors = 0
    skipped = 0
    xfailed = 0
    duration = 0.0

    for suite in suites:
        total_tests += int(suite.attrib.get("tests", 0))
        failed += int(suite.attrib.get("failures", 0))
        errors += int(suite.attrib.get("errors", 0))
        duration += float(suite.attrib.get("time", 0.0))
        for case in suite.findall("testcase"):
            skip_el = case.find("skipped")
            if skip_el is not None:
                skip_type = skip_el.attrib.get("type", "")
                if "xfail" in skip_type.lower():
                    xfailed += 1
                else:
                    skipped += 1

    if skipped == 0 and xfailed == 0:
        skipped = sum(int(suite.attrib.get("skipped", 0)) for suite in suites)

    passed = max(0, total_tests - failed - errors - skipped - xfailed)
    exitcode = 1 if (failed > 0 or errors > 0) else 0
    return ParsedSuiteReport(
        passed=passed,
        failed=failed,
        skipped=skipped,
        xfailed=xfailed,
        errors=errors,
        duration_sec=max(0.0, duration),
        exitcode=exitcode,
    )


def compute_pip_freeze_hash(freeze_output: str) -> str:
    """Compute canonical SHA-256 hex digest of sorted pip freeze lines."""
    lines = sorted(line.strip() for line in freeze_output.splitlines() if line.strip())
    canonical = "\n".join(lines)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _git_with_ssl_retry(
    git_args: list[str],
    *,
    cwd: Path | None,
    timeout_sec: float,
    runner: RunnerFn,
) -> CommandResult:
    try:
        return runner(["git", *git_args], cwd=cwd, timeout_sec=timeout_sec, check=True)
    except CommandError as exc:
        err_text = (exc.result.stderr if exc.result else "") or str(exc)
        if "SEC_E_UNTRUSTED_ROOT" in err_text or "schannel" in err_text.lower():
            logger.warning("git_schannel_retry_openssl", args=git_args)
            return runner(
                ["git", "-c", "http.sslBackend=openssl", *git_args],
                cwd=cwd,
                timeout_sec=timeout_sec,
                check=True,
            )
        raise


def _checkout_pinned_repo(
    config: TriangulateConfig,
    repo_dir: Path,
    *,
    runner: RunnerFn,
) -> bool:
    """Clone or update repo_dir, check out exact 40-char SHA, verify HEAD, and return clean status."""
    full_sha = config.repo.commit
    repo_dir.parent.mkdir(parents=True, exist_ok=True)

    if not (repo_dir / ".git").is_dir():
        if repo_dir.exists():
            shutil.rmtree(repo_dir)
        _git_with_ssl_retry(
            ["clone", config.repo.url, str(repo_dir)],
            cwd=None,
            timeout_sec=300.0,
            runner=runner,
        )
    else:
        has_commit = runner(
            ["git", "cat-file", "-e", f"{full_sha}^{{commit}}"],
            cwd=repo_dir,
            timeout_sec=15.0,
            check=False,
        )
        if has_commit.returncode != 0:
            _git_with_ssl_retry(
                ["fetch", "--tags", "--force", "origin"],
                cwd=repo_dir,
                timeout_sec=300.0,
                runner=runner,
            )

    runner(["git", "checkout", "--force", full_sha], cwd=repo_dir, timeout_sec=120.0, check=True)
    runner(["git", "clean", "-fdx"], cwd=repo_dir, timeout_sec=120.0, check=True)

    head_res = runner(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_dir,
        timeout_sec=30.0,
        check=True,
    )
    actual_head = head_res.stdout.strip().lower()
    if actual_head != full_sha.lower():
        raise PinBuildError(
            f"HEAD mismatch after checkout in {repo_dir}: "
            f"expected {full_sha}, got {actual_head!r}."
        )

    status_res = runner(
        ["git", "status", "--porcelain"],
        cwd=repo_dir,
        timeout_sec=30.0,
        check=True,
    )
    return status_res.stdout.strip() == ""


def _render_pin_dockerfile(has_tests_requirements: bool) -> str:
    install_req = (
        "RUN if [ -f requirements/tests.txt ]; then "
        "pip install --no-cache-dir -r requirements/tests.txt; fi\n"
        if has_tests_requirements
        else ""
    )
    return (
        "FROM python:3.12-slim\n\n"
        "ENV PYTHONDONTWRITEBYTECODE=1 \\\n"
        "    PYTHONUNBUFFERED=1 \\\n"
        "    PIP_NO_CACHE_DIR=1\n\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends git "
        "&& rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n"
        "COPY . /app\n"
        f"{install_req}"
        "RUN pip install --no-cache-dir -e . pytest pytest-json-report\n"
    )


def _run_in_docker(
    config: TriangulateConfig,
    repo_dir: Path,
    report_dir: Path,
    *,
    runner: RunnerFn,
) -> tuple[Path, str, str, str | None, str]:
    """Build or reuse pinned image, run pytest in CPU-limited Docker container, return outputs."""
    short_sha = config.repo.commit[:8]
    image_tag = f"triangulate-{config.repo.name}:{short_sha}"
    log_chunks: list[str] = []

    inspect_res = runner(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image_tag],
        timeout_sec=30.0,
        check=False,
    )
    if inspect_res.returncode == 0 and inspect_res.stdout.strip():
        image_id = inspect_res.stdout.strip()
        log_chunks.append(f"[docker] Reusing existing image {image_tag} ({image_id})\n")
    else:
        build_ctx = config.paths.workspace_dir / "docker_contexts" / f"{config.repo.name}-{short_sha}"
        if build_ctx.exists():
            shutil.rmtree(build_ctx)
        shutil.copytree(repo_dir, build_ctx, ignore=shutil.ignore_patterns(".git"))
        has_req = (build_ctx / "requirements" / "tests.txt").is_file()
        dockerfile_path = build_ctx / "Dockerfile.pin"
        dockerfile_path.write_text(_render_pin_dockerfile(has_req), encoding="utf-8", newline="\n")

        build_res = runner(
            ["docker", "build", "-t", image_tag, "-f", str(dockerfile_path), str(build_ctx)],
            timeout_sec=config.docker.build_timeout_sec,
            check=True,
        )
        log_chunks.append(f"[docker build]\n{build_res.stdout}\n{build_res.stderr}\n")
        inspect_after = runner(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image_tag],
            timeout_sec=30.0,
            check=True,
        )
        image_id = inspect_after.stdout.strip()

    report_dir.mkdir(parents=True, exist_ok=True)
    runner_script = report_dir / "run_suite.sh"
    runner_script.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        "python --version > /reports/python_version.txt 2>&1\n"
        "python -m pip freeze > /reports/pip_freeze.txt\n"
        "pytest --json-report --json-report-file=/reports/pytest_report.json "
        "--junitxml=/reports/junit.xml\n",
        encoding="utf-8",
        newline="\n",
    )

    run_res = runner(
        [
            "docker",
            "run",
            "--rm",
            "--cpus",
            str(config.docker.cpu_limit),
            "--memory",
            f"{config.docker.memory_mb}m",
            "--network",
            config.docker.network_mode,
            "-v",
            docker_mount_arg(repo_dir, "/app"),
            "-v",
            docker_mount_arg(report_dir, "/reports"),
            "-w",
            "/app",
            image_tag,
            "sh",
            "/reports/run_suite.sh",
        ],
        timeout_sec=config.docker.verifier_timeout_sec,
        check=False,
    )
    log_chunks.append(f"[docker run]\n{run_res.stdout}\n{run_res.stderr}\n")

    py_ver_file = report_dir / "python_version.txt"
    freeze_file = report_dir / "pip_freeze.txt"
    python_version = (
        py_ver_file.read_text(encoding="utf-8").strip() if py_ver_file.is_file() else "unknown"
    )
    freeze_text = freeze_file.read_text(encoding="utf-8") if freeze_file.is_file() else ""
    freeze_hash = compute_pip_freeze_hash(freeze_text)
    report_path = report_dir / "pytest_report.json"

    return report_path, python_version, freeze_hash, image_id, "\n".join(log_chunks)


def _find_uv_executable() -> str | None:
    if uv_path := shutil.which("uv"):
        return uv_path
    home_uv = Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    if home_uv.is_file():
        return str(home_uv)
    return None


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _run_local_dev(
    config: TriangulateConfig,
    repo_dir: Path,
    report_dir: Path,
    *,
    runner: RunnerFn,
) -> tuple[Path, str, str, None, str]:
    """Fallback execution in an isolated local Python 3.12 venv (marked non-certifiable)."""
    short_sha = config.repo.commit[:8]
    venv_dir = config.paths.workspace_dir.resolve() / "venvs" / f"{config.repo.name}-{short_sha}"
    venv_dir.parent.mkdir(parents=True, exist_ok=True)
    report_dir = report_dir.resolve()
    log_chunks: list[str] = ["[local-dev] Docker skipped; creating isolated local venv.\n"]

    uv_bin = _find_uv_executable()
    venv_py = _venv_python(venv_dir)
    if not venv_py.is_file():
        if uv_bin is not None:
            venv_res = runner(
                [uv_bin, "venv", "--python", "3.12", "--allow-existing", str(venv_dir)],
                timeout_sec=120.0,
                check=True,
            )
            log_chunks.append(f"[uv venv]\n{venv_res.stdout}\n{venv_res.stderr}\n")
        else:
            venv_res = runner(
                [sys.executable, "-m", "venv", str(venv_dir)],
                timeout_sec=120.0,
                check=True,
            )
            log_chunks.append(f"[python -m venv]\n{venv_res.stdout}\n{venv_res.stderr}\n")

    install_args = ["-e", str(repo_dir), "pytest", "pytest-json-report"]
    req_tests = repo_dir / "requirements" / "tests.txt"
    if req_tests.is_file():
        install_args.extend(["-r", str(req_tests)])

    if uv_bin is not None:
        inst_res = runner(
            [uv_bin, "pip", "install", "--python", str(venv_py), *install_args],
            timeout_sec=300.0,
            check=True,
        )
    else:
        inst_res = runner(
            [str(venv_py), "-m", "pip", "install", *install_args],
            timeout_sec=300.0,
            check=True,
        )
    log_chunks.append(f"[install]\n{inst_res.stdout}\n{inst_res.stderr}\n")

    py_res = runner([str(venv_py), "--version"], timeout_sec=30.0, check=True)
    python_version = (py_res.stdout or py_res.stderr).strip()

    if uv_bin is not None:
        freeze_res = runner(
            [uv_bin, "pip", "freeze", "--python", str(venv_py)],
            timeout_sec=60.0,
            check=True,
        )
    else:
        freeze_res = runner(
            [str(venv_py), "-m", "pip", "freeze"],
            timeout_sec=60.0,
            check=True,
        )
    freeze_hash = compute_pip_freeze_hash(freeze_res.stdout)

    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "pytest_report.json"
    junit_path = report_dir / "junit.xml"
    test_res = runner(
        [
            str(venv_py),
            "-m",
            "pytest",
            "--json-report",
            f"--json-report-file={report_path}",
            f"--junitxml={junit_path}",
        ],
        cwd=repo_dir,
        timeout_sec=config.docker.verifier_timeout_sec,
        check=False,
    )
    log_chunks.append(f"[pytest]\n{test_res.stdout}\n{test_res.stderr}\n")
    return report_path, python_version, freeze_hash, None, "\n".join(log_chunks)


def _check_baseline_expectation(
    repo_name: str,
    full_sha: str,
    parsed: ParsedSuiteReport,
) -> None:
    expected = _EXPECTED_BASELINES.get((repo_name, full_sha))
    if expected is None:
        return
    exp_passed, exp_skipped, exp_xfailed = expected
    if (
        parsed.passed != exp_passed
        or parsed.skipped != exp_skipped
        or parsed.xfailed != exp_xfailed
    ):
        logger.warning(
            "baseline_counts_differ",
            repo=repo_name,
            commit=full_sha,
            expected_passed=exp_passed,
            expected_skipped=exp_skipped,
            expected_xfailed=exp_xfailed,
            actual_passed=parsed.passed,
            actual_skipped=parsed.skipped,
            actual_xfailed=parsed.xfailed,
        )


def pin_and_build(
    config: TriangulateConfig,
    run_id: str,
    *,
    ledger: RunLedger | None = None,
    local_dev: bool = False,
    runner: RunnerFn = run_command,
) -> SuiteBuildRecord:
    """Clone at 40-char SHA, run baseline suite in Docker (or --local-dev), record and fail closed."""
    if not config.repo.is_full_sha:
        raise PinBuildError(
            f"Full 40-character SHA required for pin_and_build; got {config.repo.commit!r}."
        )

    mode: Literal["docker", "local-dev"] = "local-dev" if local_dev else "docker"
    if not local_dev:
        has_docker, reason = docker_available(runner=runner)
        if not has_docker:
            raise DockerUnavailableError(
                "Docker is unavailable on this machine "
                f"({reason}). Please install Docker Desktop with the WSL2 backend "
                "and start the Docker daemon, or pass --local-dev for non-certifiable local execution."
            )

    short_sha = config.repo.commit[:8]
    repo_dir = config.paths.workspace_dir.resolve() / "repos" / f"{config.repo.name}-{short_sha}"
    pin_evidence_dir = config.paths.evidence_dir.resolve() / "pin_build"
    pin_evidence_dir.mkdir(parents=True, exist_ok=True)

    try:
        working_tree_clean = _checkout_pinned_repo(config, repo_dir, runner=runner)
        if local_dev:
            report_path, python_version, freeze_hash, image_id, run_log = _run_local_dev(
                config, repo_dir, pin_evidence_dir, runner=runner
            )
        else:
            report_path, python_version, freeze_hash, image_id, run_log = _run_in_docker(
                config, repo_dir, pin_evidence_dir, runner=runner
            )
    except CommandError as exc:
        raise PinBuildError(str(exc)) from exc

    log_file = pin_evidence_dir / "build_and_test.log"
    log_file.write_text(run_log, encoding="utf-8")

    parsed = parse_pytest_json_report(report_path)
    _check_baseline_expectation(config.repo.name, config.repo.commit, parsed)

    is_green = (
        parsed.failed == 0
        and parsed.errors == 0
        and parsed.passed > 0
        and parsed.exitcode == 0
    )

    record = SuiteBuildRecord(
        run_id=run_id,
        repo_name=config.repo.name,
        base_commit=config.repo.commit,
        passed=parsed.passed,
        failed=parsed.failed,
        skipped=parsed.skipped,
        xfailed=parsed.xfailed,
        errors=parsed.errors,
        duration_sec=parsed.duration_sec,
        python_version=python_version,
        pip_freeze_hash=freeze_hash,
        image_id=image_id,
        working_tree_clean=working_tree_clean,
        is_green=is_green,
        mode=mode,
        certifiable=(mode == "docker" and is_green),
        report_path=str(report_path),
        log_path=str(log_file),
    )

    record_file = pin_evidence_dir / "suite_record.json"
    record_file.write_text(record.model_dump_json(indent=2), encoding="utf-8")

    if ledger is not None:
        ledger.record_suite_build(record)

    logger.info(
        "pin_and_build_completed",
        repo=config.repo.name,
        commit=config.repo.commit,
        mode=record.mode,
        certifiable=record.certifiable,
        passed=record.passed,
        failed=record.failed,
        skipped=record.skipped,
        xfailed=record.xfailed,
        errors=record.errors,
        duration_sec=round(record.duration_sec, 3),
        working_tree_clean=record.working_tree_clean,
    )

    if not record.is_green:
        raise PinBuildError(
            f"Baseline test suite for {config.repo.name}@{short_sha} is RED: "
            f"{record.failed} failed, {record.errors} errors ({record.passed} passed)."
        )

    return record
