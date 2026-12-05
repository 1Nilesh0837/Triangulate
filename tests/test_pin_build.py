"""Unit and integration tests for Phase 1: Pin and build."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from triangulate.certificate import require_certifiable_suite
from triangulate.config import TriangulateConfig, load_config
from triangulate.ledger import RunLedger
from triangulate.repo.pin import (
    DockerUnavailableError,
    PinBuildError,
    parse_junit_xml_report,
    parse_pytest_json_report,
    pin_and_build,
)
from triangulate.repo.runner import (
    CommandError,
    CommandResult,
    docker_available,
    docker_mount_arg,
    run_command,
)
from triangulate.schemas import RunRecord

FULL_SHA = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


def _isolated_config(tmp_path: Path) -> TriangulateConfig:
    return load_config(
        overrides={
            "paths": {
                "workspace_dir": str(tmp_path / "work"),
                "out_dir": str(tmp_path / "out"),
                "evidence_dir": str(tmp_path / "evidence"),
                "ledger_path": str(tmp_path / "evidence" / "ledger.sqlite3"),
                "manual_fixes_path": str(tmp_path / "evidence" / "manual_fixes.md"),
            }
        },
        env={},
    )


def _write_json_report(
    path: Path,
    *,
    passed: int,
    failed: int = 0,
    skipped: int = 0,
    xfailed: int = 0,
    error: int = 0,
    duration: float = 3.21,
    exitcode: int = 0,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "duration": duration,
        "exitcode": exitcode,
        "summary": {
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "xfailed": xfailed,
            "error": error,
            "total": passed + failed + skipped + xfailed + error,
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class FakeRunner:
    """Deterministic subprocess mock recording all invoked argv calls."""

    def __init__(
        self,
        *,
        docker_ok: bool = True,
        head_sha: str = FULL_SHA,
        dirty_tree: bool = False,
        image_exists: bool = False,
        report_counts: dict[str, int] | None = None,
    ) -> None:
        self.docker_ok = docker_ok
        self.head_sha = head_sha
        self.dirty_tree = dirty_tree
        self.image_exists = image_exists
        self.report_counts = report_counts or {
            "passed": 2434,
            "failed": 0,
            "skipped": 24,
            "xfailed": 1,
            "error": 0,
            "exitcode": 0,
        }
        self.calls: list[list[str]] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        timeout_sec: float = 300.0,
        env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> CommandResult:
        args = [str(x) for x in argv]
        self.calls.append(args)

        def _done(returncode: int = 0, stdout: str = "", stderr: str = "") -> CommandResult:
            res = CommandResult(
                argv=args,
                cwd=str(cwd) if cwd else None,
                returncode=returncode,
                stdout=stdout,
                stderr=stderr,
                duration_sec=0.05,
            )
            if check and returncode != 0:
                raise CommandError("mock command failed", result=res)
            return res

        if args[:2] == ["docker", "version"]:
            return _done(0, "27.3.1") if self.docker_ok else _done(127, "", "docker not found")

        if args[:2] == ["git", "clone"]:
            dest = Path(args[3])
            (dest / ".git").mkdir(parents=True, exist_ok=True)
            (dest / "pyproject.toml").write_text("[project]\nname='click'\n", encoding="utf-8")
            return _done(0, "Cloning into...")

        if args[:2] == ["git", "rev-parse"]:
            return _done(0, f"{self.head_sha}\n")

        if args[:2] == ["git", "status"]:
            return _done(0, " M dirty.py\n" if self.dirty_tree else "")

        if args[:3] == ["docker", "image", "inspect"]:
            if self.image_exists:
                return _done(0, "sha256:abc123456789\n")
            return _done(1, "", "No such image")

        if args[:2] == ["docker", "build"]:
            self.image_exists = True
            return _done(0, "Successfully built sha256:abc123456789\n")

        if args[:2] == ["docker", "run"]:
            # Locate mounted report dir from `-v <host>:/reports`.
            report_dir: Path | None = None
            for idx, token in enumerate(args):
                if token == "-v" and idx + 1 < len(args) and args[idx + 1].endswith(":/reports"):
                    report_dir = Path(args[idx + 1].removesuffix(":/reports"))
            assert report_dir is not None
            (report_dir / "python_version.txt").write_text("Python 3.12.13\n", encoding="utf-8")
            (report_dir / "pip_freeze.txt").write_text("click==8.5.1\npytest==9.0\n", encoding="utf-8")
            _write_json_report(report_dir / "pytest_report.json", **self.report_counts)
            return _done(self.report_counts["exitcode"], "docker pytest output")

        if len(args) >= 2 and args[1] == "venv":
            venv_dir = Path(args[-1])
            py_path = venv_dir / ("Scripts/python.exe" if (venv_dir / "Scripts").exists() else "bin/python")
            py_path.parent.mkdir(parents=True, exist_ok=True)
            (venv_dir / "Scripts").mkdir(parents=True, exist_ok=True)
            (venv_dir / "Scripts" / "python.exe").write_text("", encoding="utf-8")
            (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
            (venv_dir / "bin" / "python").write_text("", encoding="utf-8")
            return _done(0)

        if args[-1] == "--version":
            return _done(0, "Python 3.12.13\n")

        if "freeze" in args:
            return _done(0, "click==8.5.1\npytest==9.0\n")

        if "pytest" in args:
            for token in args:
                if token.startswith("--json-report-file="):
                    rpath = Path(token.split("=", 1)[1])
                    _write_json_report(rpath, **self.report_counts)
            return _done(self.report_counts["exitcode"], "local pytest output")

        return _done(0)


def test_parse_reports_and_mount_helper(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    _write_json_report(report_path, passed=2434, failed=0, skipped=24, xfailed=1, error=0, duration=4.2)
    parsed = parse_pytest_json_report(report_path)
    assert parsed.passed == 2434
    assert parsed.skipped == 24
    assert parsed.xfailed == 1
    assert parsed.failed == 0
    assert parsed.duration_sec == pytest.approx(4.2)

    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(
        '<testsuite tests="5" failures="1" errors="0" skipped="1" time="1.5">'
        '<testcase name="a"/><testcase name="b"/><testcase name="c"/>'
        '<testcase name="d"><failure message="boom"/></testcase>'
        '<testcase name="e"><skipped type="pytest.xfail"/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    xml_parsed = parse_junit_xml_report(xml_path)
    assert xml_parsed.passed == 3
    assert xml_parsed.failed == 1
    assert xml_parsed.xfailed == 1

    mount = docker_mount_arg(tmp_path / "repos" / "click", "/app")
    assert "\\" not in mount
    assert mount.endswith(":/app")


def test_runner_helper_captures_output_and_enforces_timeout(tmp_path: Path) -> None:
    import sys

    ok = run_command([sys.executable, "-c", "print('hello-runner')"], cwd=tmp_path, timeout_sec=10.0)
    assert ok.returncode == 0
    assert ok.stdout.strip() == "hello-runner"
    assert ok.timed_out is False

    with pytest.raises(CommandError):
        run_command([sys.executable, "-c", "import time; time.sleep(2)"], timeout_sec=0.1)

    missing = run_command(["definitely-nonexistent-binary-xyz"], check=False)
    assert missing.returncode == 127


def test_pin_and_build_rejects_head_mismatch(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    runner = FakeRunner(docker_ok=True, head_sha="f" * 40)
    with pytest.raises(PinBuildError, match="HEAD mismatch"):
        pin_and_build(cfg, "run-head-mismatch", runner=runner)


def test_pin_and_build_requires_docker_without_local_dev(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    runner = FakeRunner(docker_ok=False)
    with pytest.raises(DockerUnavailableError, match="Docker Desktop"):
        pin_and_build(cfg, "run-no-docker", local_dev=False, runner=runner)


def test_pin_and_build_docker_mode_records_certifiable_suite(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    runner = FakeRunner(docker_ok=True, image_exists=False)

    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="run-docker-ok",
                repo_name=cfg.repo.name,
                base_commit=cfg.repo.commit,
                n_tasks=5,
                seed=42,
                provider="replay",
                status="running",
            ),
            config_json="{}",
        )
        record = pin_and_build(cfg, "run-docker-ok", ledger=ledger, local_dev=False, runner=runner)
        builds = ledger.get_suite_builds("run-docker-ok")

    assert record.mode == "docker"
    assert record.certifiable is True
    assert record.is_green is True
    assert record.passed == 2434
    assert record.skipped == 24
    assert record.xfailed == 1
    assert record.image_id == "sha256:abc123456789"
    expected_freeze_hash = hashlib.sha256(b"click==8.5.1\npytest==9.0").hexdigest()
    assert record.pip_freeze_hash == expected_freeze_hash
    record.ensure_certifiable()
    require_certifiable_suite(record)

    assert len(builds) == 1
    assert builds[0].certifiable is True
    assert (cfg.paths.evidence_dir / "pin_build" / "suite_record.json").is_file()
    assert (cfg.paths.evidence_dir / "pin_build" / "pytest_report.json").is_file()
    assert (cfg.paths.evidence_dir / "pin_build" / "build_and_test.log").is_file()
    assert any(cmd[:3] == ["docker", "build", "-t"] and "triangulate-click:cf19179e" in cmd for cmd in runner.calls)


def test_pin_and_build_fails_closed_on_red_suite(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    runner = FakeRunner(
        docker_ok=True,
        report_counts={
            "passed": 2430,
            "failed": 2,
            "skipped": 24,
            "xfailed": 1,
            "error": 0,
            "exitcode": 1,
        },
    )
    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="run-red",
                repo_name=cfg.repo.name,
                base_commit=cfg.repo.commit,
                n_tasks=5,
                seed=42,
                provider="replay",
                status="running",
            ),
            config_json="{}",
        )
        with pytest.raises(PinBuildError, match="RED"):
            pin_and_build(cfg, "run-red", ledger=ledger, local_dev=False, runner=runner)
        builds = ledger.get_suite_builds("run-red")

    assert len(builds) == 1
    assert builds[0].is_green is False
    assert builds[0].failed == 2
    assert builds[0].certifiable is False


def test_local_dev_fallback_is_non_certifiable_and_refused(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    runner = FakeRunner(
        docker_ok=False,
        report_counts={
            "passed": 2400,
            "failed": 0,
            "skipped": 58,
            "xfailed": 1,
            "error": 0,
            "exitcode": 0,
        },
    )
    with RunLedger(cfg.paths.ledger_path) as ledger:
        ledger.create_run(
            RunRecord(
                run_id="run-local",
                repo_name=cfg.repo.name,
                base_commit=cfg.repo.commit,
                n_tasks=5,
                seed=42,
                provider="replay",
                status="running",
            ),
            config_json="{}",
        )
        record = pin_and_build(cfg, "run-local", ledger=ledger, local_dev=True, runner=runner)

    assert record.mode == "local-dev"
    assert record.certifiable is False
    assert record.image_id is None
    suite_json = json.loads((cfg.paths.evidence_dir / "pin_build" / "suite_record.json").read_text(encoding="utf-8"))
    assert suite_json["mode"] == "local-dev"
    assert suite_json["certifiable"] is False

    with pytest.raises(RuntimeError, match="mode='docker'"):
        record.ensure_certifiable()
    with pytest.raises(RuntimeError, match="mode='docker'"):
        require_certifiable_suite(record)


@pytest.mark.docker
def test_real_docker_pin_and_build(tmp_path: Path) -> None:
    has_docker, reason = docker_available()
    if not has_docker:
        pytest.skip(f"Docker unavailable: {reason}")
    cfg = _isolated_config(tmp_path)
    record = pin_and_build(cfg, "real-docker-it", local_dev=False)
    assert record.mode == "docker"
    assert record.certifiable is True
    assert record.is_green is True
    assert record.passed > 0
