"""Unit tests for the Triangulate Typer CLI."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from triangulate.cli import app

runner = CliRunner()


def test_cli_help_and_version() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "run" in result.stdout
    assert "validate" in result.stdout
    assert "report" in result.stdout
    assert "clean" in result.stdout

    ver = runner.invoke(app, ["--version"])
    assert ver.exit_code == 0
    assert "triangulate" in ver.stdout


def test_cli_run_dry_run_records_ledger(tmp_path: Path) -> None:
    cfg_text = Path("config/default.yaml").read_text(encoding="utf-8")
    ledger_path = (tmp_path / "evidence" / "ledger.sqlite3").as_posix()
    evidence_dir = (tmp_path / "evidence").as_posix()
    cfg_text = cfg_text.replace("ledger_path: evidence/ledger.sqlite3", f"ledger_path: {ledger_path}")
    cfg_text = cfg_text.replace("evidence_dir: evidence", f"evidence_dir: {evidence_dir}")
    cfg_file = tmp_path / "cfg.yaml"
    cfg_file.write_text(cfg_text, encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "run",
            "--config",
            str(cfg_file),
            "--repo",
            "click",
            "--commit",
            "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            "--tasks",
            "5",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert "Dry-run scaffold initialized" in result.stdout
    assert (tmp_path / "evidence" / "ledger.sqlite3").is_file()


def test_cli_validate_accepts_valid_harbor_task_and_rejects_broken(tmp_path: Path) -> None:
    broken = tmp_path / "broken_task"
    broken.mkdir()
    res_broken = runner.invoke(app, ["validate", str(broken)])
    assert res_broken.exit_code != 0

    task_dir = tmp_path / "valid_task"
    (task_dir / "environment").mkdir(parents=True)
    (task_dir / "solution").mkdir()
    (task_dir / "tests").mkdir()
    (task_dir / "instruction.md").write_text("# Feature\nR1. Do X.\n", encoding="utf-8")
    (task_dir / "environment" / "Dockerfile").write_text(
        "FROM python:3.12-slim\nWORKDIR /app\n", encoding="utf-8"
    )
    (task_dir / "solution" / "solve.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (task_dir / "tests" / "test.sh").write_text(
        "#!/bin/bash\necho 1 > /logs/verifier/reward.txt\n", encoding="utf-8"
    )
    (task_dir / "task.toml").write_text(
        'schema_version = "1.4"\n\n'
        '[verifier]\n'
        'timeout_sec = 300.0\n'
        'environment_mode = "separate"\n\n'
        '[agent]\n'
        'timeout_sec = 300.0\n'
        'user = "agent"\n\n'
        '[environment]\n'
        'build_timeout_sec = 600.0\n',
        encoding="utf-8",
    )

    res_valid = runner.invoke(app, ["validate", str(task_dir), "--no-strict-lint"])
    assert res_valid.exit_code == 0, res_valid.stdout
