"""Phase 4: Blind Test Writer generating clause-cited fail_to_pass tests."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from pydantic import BaseModel, Field

from triangulate.agents.sandbox import RoleSandbox
from triangulate.llm.cache import LLMMessage
from triangulate.llm.client import LLMClient
from triangulate.llm.json_utils import parse_llm_json
from triangulate.logging_utils import get_logger
from triangulate.schemas import Spec

logger = get_logger(__name__)

_CLAUSE_TAG_RE = re.compile(r"\b(R[1-9]\d*)\b")


class TestAuditError(RuntimeError):
    """Raised when generated tests contain orphan assertions, missing citations, or syntax errors."""

    __test__ = False


class ClauseAuditResult(BaseModel):
    """Summary of clause citations across all generated test functions."""

    test_to_clause: dict[str, str] = Field(default_factory=dict)
    clauses_covered: list[str] = Field(default_factory=list)
    test_count: int = Field(default=0, ge=0)


def _extract_marker_clauses(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    found: list[str] = []
    for dec in func.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and dec.func.attr == "clause"
            and isinstance(dec.func.value, ast.Attribute)
            and dec.func.value.attr == "mark"
        ):
            for arg in dec.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.extend(_CLAUSE_TAG_RE.findall(arg.value))
    return found


def validate_clause_citations(
    test_source: str,
    valid_clause_ids: set[str],
) -> ClauseAuditResult:
    """Verify every test_* function cites exactly one valid R1..Rn clause and no orphan asserts exist."""
    try:
        tree = ast.parse(test_source)
    except SyntaxError as exc:
        raise TestAuditError(f"Generated test file has syntax error: {exc}") from exc

    # Reject top-level orphan assert statements outside test functions.
    for node in tree.body:
        if isinstance(node, ast.Assert):
            raise TestAuditError(
                f"Orphan top-level assertion on line {node.lineno}: all assertions must live inside clause-cited test functions."
            )

    test_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            test_funcs.append(node)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    test_funcs.append(child)

    if not test_funcs:
        raise TestAuditError("Generated test suite contains zero test_* functions.")

    test_to_clause: dict[str, str] = {}
    for func in test_funcs:
        marker_clauses = _extract_marker_clauses(func)
        doc = ast.get_docstring(func) or ""
        doc_clauses = _CLAUSE_TAG_RE.findall(doc)
        cited = list(dict.fromkeys([*marker_clauses, *doc_clauses]))

        if not cited:
            raise TestAuditError(
                f"Orphan test {func.name!r}: every fail_to_pass test must cite exactly one clause (e.g. @pytest.mark.clause('R1'))."
            )
        if len(cited) > 1:
            raise TestAuditError(
                f"Test {func.name!r} cites multiple clauses {cited}; each test must cite exactly one clause."
            )
        clause_id = cited[0]
        if clause_id not in valid_clause_ids:
            raise TestAuditError(
                f"Test {func.name!r} cites unknown clause {clause_id!r}; valid clauses: {sorted(valid_clause_ids)}."
            )
        has_assert = any(isinstance(sub, ast.Assert) for sub in ast.walk(func))
        has_raises = "raises" in ast.unparse(func)
        if not (has_assert or has_raises):
            raise TestAuditError(f"Test {func.name!r} has no assertion or pytest.raises check.")
        test_to_clause[func.name] = clause_id

    return ClauseAuditResult(
        test_to_clause=test_to_clause,
        clauses_covered=sorted(set(test_to_clause.values())),
        test_count=len(test_to_clause),
    )


def _repo_public_context(sandbox: RoleSandbox, max_files: int = 8) -> str:
    py_files = [
        rel
        for rel in sandbox.list_files()
        if rel.startswith("repo/src/") and rel.endswith(".py")
    ][:max_files]
    snippets: list[str] = []
    for rel in py_files:
        text = sandbox.read_text(rel)
        snippets.append(f"### {rel}\n```python\n{text[:2000]}\n```")
    return "\n\n".join(snippets)


def generate_tests(
    llm: LLMClient,
    spec: Spec,
    sandbox: RoleSandbox,
    *,
    feedback: str | None = None,
    max_attempts: int = 2,
) -> tuple[Path, ClauseAuditResult]:
    """Generate clause-traced pytest tests seeing ONLY instruction.md and pinned repo inside sandbox."""
    if sandbox.role != "test_writer":
        raise ValueError(f"Expected 'test_writer' sandbox, got {sandbox.role!r}.")

    instruction_text = sandbox.read_text("instruction.md")
    repo_context = _repo_public_context(sandbox)
    valid_clauses = {c.clause_id for c in spec.clauses}

    last_error = ""
    for attempt in range(1, max_attempts + 1):
        extra_feedback = "\n".join(x for x in (feedback, last_error) if x)
        system_msg = LLMMessage(
            role="system",
            content=(
                "You are Test Writer for Triangulate. You see ONLY instruction.md and the "
                "base repository (NO oracle or reference solution).\n"
                "Write a self-contained pytest module `test_feature.py` where EVERY `test_*` "
                "function verifies ONE requirement clause using `@pytest.mark.clause('R1')` "
                "AND docstring `[R1]`.\n"
                "Do not leave orphan assertions or uncited tests.\n"
                'Return JSON ONLY: {"test_code": "<full python file>"}.'
            ),
        )
        user_msg = LLMMessage(
            role="user",
            content=(
                f"instruction.md:\n{instruction_text}\n\n"
                f"Valid clause IDs: {sorted(valid_clauses)}\n\n"
                f"Base repo files:\n{repo_context}\n"
                + (f"\nFeedback to address:\n{extra_feedback}\n" if extra_feedback else "")
            ),
        )
        resp = llm.complete("test_writer", [system_msg, user_msg], response_format="json")
        payload = parse_llm_json(resp.content)
        if not isinstance(payload, dict) or not isinstance(payload.get("test_code"), str):
            last_error = "Response JSON must contain string field 'test_code'."
            continue

        test_code = payload["test_code"]
        try:
            audit = validate_clause_citations(test_code, valid_clauses)
        except TestAuditError as exc:
            last_error = str(exc)
            logger.warning("test_writer_audit_failed", attempt=attempt, error=last_error)
            continue

        out_path = sandbox.write_text("generated_tests/test_feature.py", test_code)
        logger.info(
            "test_writer_generated",
            candidate_id=spec.candidate_id,
            test_count=audit.test_count,
            clauses_covered=audit.clauses_covered,
        )
        return out_path, audit

    raise TestAuditError(
        f"Test Writer failed clause citation audit after {max_attempts} attempts: {last_error}"
    )


def repair_tests(
    llm: LLMClient,
    spec: Spec,
    sandbox: RoleSandbox,
    failure_feedback: str,
) -> tuple[Path, ClauseAuditResult]:
    """Repair over-strict or weak tests given behavioral feedback (never seeing oracle code)."""
    return generate_tests(llm, spec, sandbox, feedback=failure_feedback, max_attempts=2)
