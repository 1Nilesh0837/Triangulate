"""Phase 2: Tree-sitter symbol graph, coverage.py map, and upstream git/changelog intel."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import tree_sitter
import tree_sitter_python
from pydantic import BaseModel, Field

from triangulate.repo.runner import RunnerFn, run_command

_PY_LANGUAGE = tree_sitter.Language(tree_sitter_python.language())


class SymbolInfo(BaseModel):
    """Public class, function, method, or Click option/command extension point."""

    module: str
    qualified_name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    decorators: list[str] = Field(default_factory=list)
    coverage_pct: float | None = None


class FileCoverage(BaseModel):
    """Line coverage statistics for a single Python source file."""

    file_path: str
    covered_lines: int = 0
    num_statements: int = 0
    percent_covered: float = 0.0
    missing_lines: list[int] = Field(default_factory=list)


class UpstreamIntel(BaseModel):
    """Upstream tags, post-base commits, and changelog excerpts for novelty checks."""

    base_commit: str
    tags: list[str] = Field(default_factory=list)
    upstream_commits: list[str] = Field(default_factory=list)
    changelog_excerpt: str = ""
    head_symbols: list[str] = Field(default_factory=list)


class RepoIntel(BaseModel):
    """Aggregated symbol graph and coverage map fed to the Repo Scout."""

    repo_name: str
    base_commit: str
    symbols: list[SymbolInfo] = Field(default_factory=list)
    file_coverage: dict[str, FileCoverage] = Field(default_factory=dict)
    weakly_covered_symbols: list[SymbolInfo] = Field(default_factory=list)
    extension_points: list[str] = Field(default_factory=list)
    internal_symbol_names: list[str] = Field(default_factory=list)
    summary_markdown: str = ""


def _node_text(node: tree_sitter.Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_file_symbols(
    file_path: Path,
    rel_path: str,
    module_name: str,
) -> tuple[list[SymbolInfo], list[str]]:
    """Parse one Python file with tree-sitter and return (public_symbols, internal_names)."""
    source_bytes = file_path.read_bytes()
    parser = tree_sitter.Parser(_PY_LANGUAGE)
    tree = parser.parse(source_bytes)

    public_symbols: list[SymbolInfo] = []
    internal_names: list[str] = []

    def visit(node: tree_sitter.Node, class_prefix: str | None = None, decorators: list[str] | None = None) -> None:
        if node.type == "decorated_definition":
            decs: list[str] = []
            definition: tree_sitter.Node | None = None
            for child in node.children:
                if child.type == "decorator":
                    decs.append(_node_text(child, source_bytes).strip())
                elif child.type in ("function_definition", "class_definition"):
                    definition = child
            if definition is not None:
                visit(definition, class_prefix=class_prefix, decorators=decs)
            return

        if node.type == "class_definition":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes)
            qual = f"{module_name}.{name}"
            if name.startswith("_"):
                internal_names.append(name)
            else:
                public_symbols.append(
                    SymbolInfo(
                        module=module_name,
                        qualified_name=qual,
                        kind="class",
                        file_path=rel_path,
                        start_line=node.start_point.row + 1,
                        end_line=node.end_point.row + 1,
                        decorators=decorators or [],
                    )
                )
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.children:
                    visit(child, class_prefix=name)
            return

        if node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes)
            qual = f"{module_name}.{class_prefix}.{name}" if class_prefix else f"{module_name}.{name}"
            is_private = name.startswith("_") and not (name.startswith("__") and name.endswith("__"))
            if is_private:
                internal_names.append(name)
            elif class_prefix is not None and class_prefix.startswith("_"):
                internal_names.append(f"{class_prefix}.{name}")
            else:
                kind = "method" if class_prefix else "function"
                public_symbols.append(
                    SymbolInfo(
                        module=module_name,
                        qualified_name=qual,
                        kind=kind,
                        file_path=rel_path,
                        start_line=node.start_point.row + 1,
                        end_line=node.end_point.row + 1,
                        decorators=decorators or [],
                    )
                )
            return

        for child in node.children:
            if node.type == "module":
                visit(child)

    visit(tree.root_node)
    return public_symbols, internal_names


def parse_coverage_json(coverage_json_path: Path, repo_dir: Path) -> dict[str, FileCoverage]:
    """Parse coverage.py JSON output into relative-path FileCoverage objects."""
    if not coverage_json_path.is_file():
        return {}
    raw: Any = json.loads(coverage_json_path.read_text(encoding="utf-8"))
    files_raw = raw.get("files", {}) if isinstance(raw, dict) else {}
    out: dict[str, FileCoverage] = {}
    repo_resolved = repo_dir.resolve()
    for path_key, entry in files_raw.items():
        if not isinstance(entry, dict):
            continue
        candidate_path = Path(path_key)
        if candidate_path.is_absolute():
            try:
                rel = candidate_path.resolve().relative_to(repo_resolved).as_posix()
            except ValueError:
                rel = candidate_path.as_posix()
        else:
            rel = Path(path_key).as_posix()
        summary = entry.get("summary", {})
        missing = entry.get("missing_lines", [])
        out[rel] = FileCoverage(
            file_path=rel,
            covered_lines=int(summary.get("covered_lines", 0)),
            num_statements=int(summary.get("num_statements", 0)),
            percent_covered=float(summary.get("percent_covered", 0.0)),
            missing_lines=[int(x) for x in missing if isinstance(x, int)],
        )
    return out


def compute_coverage_map(
    repo_dir: Path,
    package_src: Path,
    output_json: Path,
    *,
    python_exe: str | None = None,
    runner: RunnerFn = run_command,
) -> dict[str, FileCoverage]:
    """Execute coverage.py over the repo's pytest suite and return FileCoverage map."""
    py_bin = python_exe or sys.executable
    output_json.parent.mkdir(parents=True, exist_ok=True)
    cov_data_file = output_json.parent / ".coverage"

    runner(
        [
            py_bin,
            "-m",
            "coverage",
            "run",
            f"--data-file={cov_data_file}",
            f"--source={package_src}",
            "-m",
            "pytest",
            "-q",
        ],
        cwd=repo_dir,
        timeout_sec=300.0,
        check=False,
    )
    runner(
        [
            py_bin,
            "-m",
            "coverage",
            "json",
            f"--data-file={cov_data_file}",
            "-o",
            str(output_json),
        ],
        cwd=repo_dir,
        timeout_sec=60.0,
        check=False,
    )
    return parse_coverage_json(output_json, repo_dir)


def _find_package_root(repo_dir: Path, repo_name: str) -> Path:
    src_pkg = repo_dir / "src" / repo_name
    if src_pkg.is_dir():
        return src_pkg
    flat_pkg = repo_dir / repo_name
    if flat_pkg.is_dir():
        return flat_pkg
    src_dir = repo_dir / "src"
    if src_dir.is_dir():
        return src_dir
    return repo_dir


def build_repo_intel(
    repo_dir: Path,
    repo_name: str,
    base_commit: str,
    *,
    coverage_json_path: Path | None = None,
    run_coverage: bool = False,
    coverage_python: str | None = None,
    weak_threshold_pct: float = 85.0,
    runner: RunnerFn = run_command,
) -> RepoIntel:
    """Build tree-sitter symbol graph and coverage map for the pinned repository."""
    package_root = _find_package_root(repo_dir, repo_name)
    all_symbols: list[SymbolInfo] = []
    internal_names: set[str] = set()

    for py_file in sorted(package_root.rglob("*.py")):
        rel_path = py_file.relative_to(repo_dir).as_posix()
        rel_to_pkg = py_file.relative_to(package_root.parent).with_suffix("")
        module_name = ".".join(
            part for part in rel_to_pkg.parts if part != "__init__"
        ) or repo_name
        syms, internals = _extract_file_symbols(py_file, rel_path, module_name)
        all_symbols.extend(syms)
        internal_names.update(internals)

    cov_map: dict[str, FileCoverage] = {}
    if coverage_json_path is not None and coverage_json_path.is_file():
        cov_map = parse_coverage_json(coverage_json_path, repo_dir)
    elif run_coverage:
        out_json = coverage_json_path or (repo_dir / ".triangulate_coverage.json")
        cov_map = compute_coverage_map(
            repo_dir,
            package_root,
            out_json,
            python_exe=coverage_python,
            runner=runner,
        )

    weak_symbols: list[SymbolInfo] = []
    enriched_symbols: list[SymbolInfo] = []
    for sym in all_symbols:
        fc = cov_map.get(sym.file_path)
        if fc is not None and fc.num_statements > 0:
            missing_set = set(fc.missing_lines)
            sym_lines = set(range(sym.start_line, sym.end_line + 1))
            missed_in_sym = len(sym_lines & missing_set)
            total_in_sym = max(1, len(sym_lines))
            pct = max(0.0, 100.0 * (1.0 - missed_in_sym / total_in_sym))
            sym = sym.model_copy(update={"coverage_pct": round(pct, 1)})
            if pct < weak_threshold_pct:
                weak_symbols.append(sym)
        enriched_symbols.append(sym)

    # Highlight primary public extension points (classes + top-level public functions/decorators),
    # excluding private submodule helpers (e.g. pkg._internal.*).
    extension_points = [
        sym.qualified_name
        for sym in enriched_symbols
        if not any(part.startswith("_") for part in sym.module.split("."))
        and (
            sym.kind == "class" or any("option" in d or "command" in d for d in sym.decorators)
        )
    ][:60]

    lines = [
        f"# Repo Intelligence: {repo_name} @ {base_commit[:12]}",
        f"- Total public symbols: {len(enriched_symbols)}",
        f"- Files with coverage data: {len(cov_map)}",
        f"- Weakly covered symbols (<{weak_threshold_pct:.0f}%): {len(weak_symbols)}",
        "",
        "## Primary Extension Points",
    ]
    for ext in extension_points[:30]:
        lines.append(f"- {ext}")
    if weak_symbols:
        lines.append("")
        lines.append("## Weakly Covered Symbols")
        for sym in weak_symbols[:25]:
            lines.append(
                f"- {sym.qualified_name} ({sym.file_path}:{sym.start_line}-{sym.end_line}, "
                f"cov={sym.coverage_pct}%)"
            )

    return RepoIntel(
        repo_name=repo_name,
        base_commit=base_commit,
        symbols=enriched_symbols,
        file_coverage=cov_map,
        weakly_covered_symbols=weak_symbols,
        extension_points=extension_points,
        internal_symbol_names=sorted(internal_names),
        summary_markdown="\n".join(lines),
    )


def collect_upstream_intel(
    repo_dir: Path,
    base_commit: str,
    *,
    runner: RunnerFn = run_command,
) -> UpstreamIntel:
    """Gather upstream tags, commits after base_commit, and changelog text via git."""
    tags_res = runner(
        ["git", "tag", "--sort=-creatordate"],
        cwd=repo_dir,
        timeout_sec=30.0,
        check=False,
    )
    tags = [t.strip() for t in tags_res.stdout.splitlines() if t.strip()][:30]

    # Compare base_commit against upstream default ref (origin/HEAD, origin/main, or HEAD).
    upstream_ref = "HEAD"
    for ref in ("origin/main", "origin/master", "origin/HEAD"):
        probe = runner(["git", "rev-parse", "--verify", ref], cwd=repo_dir, timeout_sec=15.0, check=False)
        if probe.returncode == 0:
            upstream_ref = ref
            break

    log_res = runner(
        ["git", "log", f"{base_commit}..{upstream_ref}", "--oneline", "-n", "100"],
        cwd=repo_dir,
        timeout_sec=30.0,
        check=False,
    )
    commits = [line.strip() for line in log_res.stdout.splitlines() if line.strip()]

    changelog_text = ""
    for fname in ("CHANGES.md", "CHANGES.rst", "CHANGELOG.md", "CHANGELOG"):
        fpath = repo_dir / fname
        if fpath.is_file():
            changelog_text = fpath.read_text(encoding="utf-8", errors="replace")[:12000]
            break

    return UpstreamIntel(
        base_commit=base_commit,
        tags=tags,
        upstream_commits=commits,
        changelog_excerpt=changelog_text,
    )
