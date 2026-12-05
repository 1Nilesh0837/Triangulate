"""Typer CLI entrypoint for Triangulate."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import typer
from harbor.models.task.task import Task
from rich.console import Console

from triangulate import __version__
from triangulate.agents.scout import ScoutError
from triangulate.config import ConfigError, LLMProvider, TriangulateConfig, load_config
from triangulate.ledger import RunLedger
from triangulate.llm.client import LLMClient, LLMProviderError, ReplayCacheMissError
from triangulate.logging_utils import (
    bind_run_context,
    clear_run_context,
    configure_logging,
    get_logger,
)
from triangulate.packager import lint_harbor_task
from triangulate.pipeline import run_pipeline
from triangulate.repo.pin import DockerUnavailableError, PinBuildError
from triangulate.repo.runner import safe_rmtree
from triangulate.report.renderer import render_static_report
from triangulate.schemas import RunRecord

app = typer.Typer(
    name="triangulate",
    help="Triangulate — Eval Assurance coding-task factory for Harbor 0.25.x.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"triangulate {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option(
            "--version",
            "-v",
            help="Show Triangulate version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = None,
) -> None:
    """Triangulate CLI root."""


def _make_run_id(repo_name: str, seed: int) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    short = uuid4().hex[:6]
    return f"{repo_name}-{seed}-{stamp}-{short}"


def _build_overrides(
    *,
    repo: str | None,
    commit: str | None,
    tasks: int | None,
    provider: LLMProvider | None,
    seed: int | None,
) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    if repo is not None or commit is not None:
        repo_override: dict[str, Any] = {}
        if repo is not None:
            repo_override["name"] = repo
        if commit is not None:
            repo_override["commit"] = commit
        overrides["repo"] = repo_override
    if tasks is not None or seed is not None:
        gen_override: dict[str, Any] = {}
        if tasks is not None:
            gen_override["n_tasks"] = tasks
        if seed is not None:
            gen_override["seed"] = seed
        overrides["generation"] = gen_override
    if provider is not None:
        overrides["llm"] = {"provider": provider.value}
    return overrides


@app.command()
def run(
    repo: Annotated[
        str | None,
        typer.Option("--repo", help="Target repository name (e.g., click)."),
    ] = None,
    commit: Annotated[
        str | None,
        typer.Option("--commit", help="Pinned full 40-character commit SHA."),
    ] = None,
    tasks: Annotated[
        int | None,
        typer.Option("--tasks", min=1, help="Number of diverse certified tasks to ship."),
    ] = None,
    config_path: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to YAML configuration file."),
    ] = None,
    provider: Annotated[
        LLMProvider | None,
        typer.Option(
            "--provider",
            help="Override LLM provider (replay, anthropic, openai-compatible).",
        ),
    ] = None,
    seed: Annotated[
        int | None,
        typer.Option("--seed", help="Override deterministic seed."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Initialize config, ledger, and logging without executing Docker/LLM stages.",
        ),
    ] = False,
    local_dev: Annotated[
        bool,
        typer.Option(
            "--local-dev",
            help="Fallback to a local venv when Docker is unavailable (marks build non-certifiable).",
        ),
    ] = False,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            min=1,
            help="Maximum parallel workers for candidate evaluation and mutation testing.",
        ),
    ] = 2,
    resume_run_id: Annotated[
        str | None,
        typer.Option(
            "--resume-run",
            help="Resume a previous run_id, skipping stages already persisted in the SQLite ledger.",
        ),
    ] = None,
) -> None:
    """Run the 8-stage Triangulate coding-task factory."""
    try:
        overrides = _build_overrides(
            repo=repo,
            commit=commit,
            tasks=tasks,
            provider=provider,
            seed=seed,
        )
        cfg: TriangulateConfig = load_config(config_path, overrides=overrides)
    except ConfigError as exc:
        console.print(f"[red]Configuration error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    run_id = resume_run_id or _make_run_id(cfg.repo.name, cfg.generation.seed)
    run_log_path = cfg.paths.evidence_dir / "runs" / run_id / "pipeline.jsonl"
    configure_logging(log_file=run_log_path)
    bind_run_context(
        run_id=run_id,
        repo=cfg.repo.name,
        commit=cfg.repo.commit,
        provider=cfg.llm.provider.value,
    )
    logger = get_logger("triangulate.cli")

    try:
        with RunLedger(cfg.paths.ledger_path) as ledger:
            if not (resume_run_id and ledger.get_run(run_id) is not None):
                ledger.create_run(
                    RunRecord(
                        run_id=run_id,
                        repo_name=cfg.repo.name,
                        base_commit=cfg.repo.commit,
                        n_tasks=cfg.generation.n_tasks,
                        seed=cfg.generation.seed,
                        provider=cfg.llm.provider.value,
                        status="initialized" if dry_run else "running",
                    ),
                    config_json=cfg.model_dump_json(),
                )
            logger.info(
                "run_initialized",
                n_tasks=cfg.generation.n_tasks,
                over_generation=cfg.generation.over_generation,
                dry_run=dry_run,
                resume=bool(resume_run_id),
            )

            console.print(
                f"[bold]Triangulate {__version__}[/bold] | "
                f"run_id=[cyan]{run_id}[/cyan] | "
                f"repo=[green]{cfg.repo.name}[/green]@{cfg.repo.commit[:12]} | "
                f"tasks={cfg.generation.n_tasks} | provider={cfg.llm.provider.value}"
            )
            console.print(
                "[1/8] pin+build  [2/8] scout  [3/8] novelty  [4/8] spec  "
                "[5/8] blind build  [6/8] triangulate  [7/8] harden  [8/8] harbor"
            )

            if dry_run:
                ledger.finish_run(run_id, status="dry_run_ok")
                console.print(
                    f"[green]Dry-run scaffold initialized.[/green] Ledger: {cfg.paths.ledger_path}"
                )
                return

            llm = LLMClient(cfg)
            try:
                summary = run_pipeline(
                    cfg,
                    run_id,
                    ledger,
                    llm,
                    local_dev=local_dev,
                    workers=workers,
                    resume_run_id=resume_run_id,
                    emit=lambda line: console.print(line, markup=False),
                )
            except (
                DockerUnavailableError,
                PinBuildError,
                ScoutError,
                ReplayCacheMissError,
                LLMProviderError,
                RuntimeError,
            ) as exc:
                ledger.finish_run(run_id, status="failed")
                console.print("[red]Pipeline failed:[/red] ", end="")
                console.print(str(exc), markup=False)
                raise typer.Exit(code=1) from exc

            ledger.finish_run(run_id, status="completed")
            report_path = render_static_report(
                summary.run_id,
                cfg.paths.evidence_dir / "report" / "index.html",
                config=cfg,
                ledger=ledger,
            )
            console.print(
                f"[green]Pipeline complete:[/green] {len(summary.certificates)}/{cfg.generation.n_tasks} "
                f"tasks certified, {len(summary.failure_cases)} failure case(s) logged. "
                f"Dashboard: {report_path}"
            )
            return
    finally:
        clear_run_context()


@app.command()
def validate(
    task_dir: Annotated[
        Path,
        typer.Argument(help="Path to a Harbor 0.25.x task directory to validate."),
    ],
    strict_lint: Annotated[
        bool,
        typer.Option("--strict-lint/--no-strict-lint", help="Run `harbor lint` checks."),
    ] = True,
) -> None:
    """Validate a Harbor 0.25.x task package structure and lint rules."""
    resolved = task_dir.resolve()
    if not resolved.is_dir():
        console.print(f"[red]Task directory not found:[/red] {resolved}")
        raise typer.Exit(code=2)

    if not Task.is_valid_dir(resolved):
        console.print(f"[red]Invalid Harbor task layout:[/red] {resolved}")
        raise typer.Exit(code=1)

    if strict_lint:
        findings = lint_harbor_task(resolved)
        if findings:
            for finding in findings:
                console.print(f"[yellow]{finding.rule}[/yellow] {finding.path}: {finding.message}")
            raise typer.Exit(code=1)

    console.print(f"[green]Harbor task valid:[/green] {resolved}")


@app.command()
def report(
    run_id: Annotated[
        str | None,
        typer.Option("--run-id", help="Run ID to render report for (default: latest)."),
    ] = None,
    config_path: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to YAML configuration file."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Output HTML file path."),
    ] = None,
) -> None:
    """Generate the self-contained Jinja2 static HTML dashboard."""
    cfg = load_config(config_path)
    out_path = output or (cfg.paths.evidence_dir / "report" / "index.html")
    with RunLedger(cfg.paths.ledger_path) as ledger:
        target_run = run_id or ledger.get_latest_run_id()
        if target_run is None:
            console.print("[red]No runs found in SQLite ledger.[/red]")
            raise typer.Exit(code=1)
        rendered = render_static_report(target_run, out_path, config=cfg, ledger=ledger)
    console.print(f"[green]Static HTML report written:[/green] {rendered.resolve()}")


@app.command()
def clean(
    all_outputs: Annotated[
        bool,
        typer.Option("--all", help="Also remove out/, evidence/, and .cache/llm/."),
    ] = False,
    config_path: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to YAML configuration file."),
    ] = None,
) -> None:
    """Clean temporary working directories."""
    cfg = load_config(config_path)
    targets = [cfg.paths.workspace_dir]
    if all_outputs:
        targets.extend([cfg.paths.out_dir, cfg.paths.evidence_dir, cfg.llm.cache_dir])

    removed: list[Path] = []
    for target in targets:
        if target.exists():
            safe_rmtree(target)
            removed.append(target)

    console.print(
        f"[green]Cleaned {len(removed)} path(s):[/green] "
        + (", ".join(str(p) for p in removed) if removed else "nothing to remove")
    )
