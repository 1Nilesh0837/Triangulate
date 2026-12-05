"""Shared subprocess execution helper with strict timeouts and no shell=True."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class CommandResult(BaseModel):
    """Captured output and timing from a subprocess invocation."""

    argv: list[str] = Field(..., min_length=1)
    cwd: str | None = None
    returncode: int
    stdout: str = ""
    stderr: str = ""
    duration_sec: float = Field(default=0.0, ge=0.0)
    timed_out: bool = False


class CommandError(RuntimeError):
    """Raised when a subprocess invocation fails or times out."""

    def __init__(self, message: str, *, result: CommandResult | None = None) -> None:
        super().__init__(message)
        self.result = result


RunnerFn = Callable[..., CommandResult]


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout_sec: float = 300.0,
    env: Mapping[str, str] | None = None,
    check: bool = True,
) -> CommandResult:
    """Execute argv without shell=True, capturing UTF-8 stdout/stderr and enforcing timeout."""
    args = [str(part) for part in argv]
    if not args:
        raise ValueError("argv must contain at least one element.")

    merged_env: dict[str, str] | None = None
    if env is not None:
        merged_env = dict(os.environ)
        merged_env.update(env)

    started = time.monotonic()
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=merged_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        stdout_text = exc.stdout if isinstance(exc.stdout, str) else (
            exc.stdout.decode("utf-8", errors="replace") if exc.stdout else ""
        )
        stderr_text = exc.stderr if isinstance(exc.stderr, str) else (
            exc.stderr.decode("utf-8", errors="replace") if exc.stderr else ""
        )
        timeout_res = CommandResult(
            argv=args,
            cwd=str(cwd) if cwd is not None else None,
            returncode=-1,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_sec=elapsed,
            timed_out=True,
        )
        if check:
            raise CommandError(
                f"Command timed out after {timeout_sec:.1f}s: {' '.join(args)}",
                result=timeout_res,
            ) from exc
        return timeout_res
    except FileNotFoundError as exc:
        elapsed = time.monotonic() - started
        missing_res = CommandResult(
            argv=args,
            cwd=str(cwd) if cwd is not None else None,
            returncode=127,
            stdout="",
            stderr=str(exc),
            duration_sec=elapsed,
            timed_out=False,
        )
        if check:
            raise CommandError(
                f"Executable not found: {args[0]!r}",
                result=missing_res,
            ) from exc
        return missing_res

    elapsed = time.monotonic() - started
    result = CommandResult(
        argv=args,
        cwd=str(cwd) if cwd is not None else None,
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        duration_sec=elapsed,
        timed_out=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:800]
        raise CommandError(
            f"Command exited {result.returncode}: {' '.join(args)}"
            + (f"\n{detail}" if detail else ""),
            result=result,
        )
    return result


def docker_available(runner: RunnerFn = run_command) -> tuple[bool, str]:
    """Return (True, server_version) if Docker daemon is reachable, else (False, reason)."""
    result = runner(
        ["docker", "version", "--format", "{{.Server.Version}}"],
        timeout_sec=15.0,
        check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return True, result.stdout.strip()
    reason = (result.stderr or result.stdout).strip() or f"exit code {result.returncode}"
    return False, reason


def safe_rmtree(path: Path) -> None:
    """Remove a directory tree even when Windows marks .git/objects files read-only."""
    if not path.exists():
        return

    def _on_exc(func: Callable[[str], Any], target_path: str, exc: BaseException) -> None:
        if isinstance(exc, PermissionError):
            os.chmod(target_path, stat.S_IWRITE)
            func(target_path)
            return
        raise exc

    shutil.rmtree(path, onexc=_on_exc)


def docker_mount_arg(host_path: Path, container_path: str, *, read_only: bool = False) -> str:
    """Format a cross-platform Docker -v mount using POSIX-normalized absolute host paths."""
    host_resolved = host_path.resolve().as_posix()
    suffix = ":ro" if read_only else ""
    return f"{host_resolved}:{container_path}{suffix}"
