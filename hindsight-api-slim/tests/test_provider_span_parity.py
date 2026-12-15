"""Every provider that reports a successful call to metrics must also trace it (#5381).

``LLMProvider`` records spans only for failed calls; a successful call's span is the
provider's job. Cursor and Claude Code's ``call_with_tools`` forgot it, so their
successful calls never reached the traces and no test noticed — the provider that
forgets is by definition the one nobody wrote a span test for. This guard runs over
the whole provider family instead.
"""

import ast
from pathlib import Path

import hindsight_api.engine.providers as providers_pkg

_PROVIDERS_DIR = Path(providers_pkg.__file__).parent


def _record_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "record_llm_call"
    ]


def _has_kwarg(call: ast.Call, name: str, value: object = ...) -> bool:
    for kw in call.keywords:
        if kw.arg == name:
            return value is ... or (isinstance(kw.value, ast.Constant) and kw.value.value == value)
    return False


def test_every_successful_metric_has_a_matching_span():
    checked = 0
    for path in sorted(_PROVIDERS_DIR.glob("*.py")):
        calls = _record_calls(ast.parse(path.read_text()))
        # Metrics calls carry ``success=``; span calls carry ``messages=``.
        successes = sum(1 for c in calls if _has_kwarg(c, "success", True))
        spans = sum(1 for c in calls if _has_kwarg(c, "messages"))
        assert spans >= successes, (
            f"{path.name} records {successes} successful call(s) to metrics but only {spans} span(s)"
        )
        checked += successes
    assert checked > 0, "no provider records successful calls — the scan is broken"


_ENGINE_DIR = _PROVIDERS_DIR.parent


def _calls_named(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", None)) == name for n in ast.walk(node)
    )


def _is_retry_loop(loop: ast.AST) -> bool:
    """``for attempt in range(...)``, or a ``while`` loop counting ``attempt += 1`` (codex)."""
    if isinstance(loop, ast.For):
        return isinstance(loop.target, ast.Name) and "attempt" in loop.target.id
    return isinstance(loop, ast.While) and any(
        isinstance(n, ast.AugAssign) and getattr(n.target, "id", None) == "attempt" for n in ast.walk(loop)
    )


def _is_retry_point(stmt: ast.stmt) -> bool:
    """A statement that starts the next attempt: loop back, back off, or call itself again."""
    if isinstance(stmt, ast.Continue):
        return True
    if _calls_named(stmt, "sleep"):
        return True
    return isinstance(stmt, ast.Return) and any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "call"
        and getattr(n.func.value, "id", None) == "self"
        for n in ast.walk(stmt)
    )


def _unrecorded_retries(body: list[ast.stmt], record: str, recorded: bool = False) -> list[int]:
    """Lines in ``body`` that retry with no ``record`` call before them on their path."""
    missed: list[int] = []
    for stmt in body:
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue  # an inner loop's continue is not this loop's retry
        blocks = [getattr(stmt, f) for f in ("body", "orelse", "finalbody") if isinstance(getattr(stmt, f, None), list)]
        blocks += [h.body for h in getattr(stmt, "handlers", [])]
        blocks += [c.body for c in getattr(stmt, "cases", [])]
        if blocks:
            for block in blocks:
                missed += _unrecorded_retries(block, record, recorded)
        elif _calls_named(stmt, record):
            recorded = True
        elif _is_retry_point(stmt) and not recorded:
            missed.append(stmt.lineno)
    return missed


# Every file holding a retry loop around a traced model call, with the helper that traces
# a retried attempt there. LLM providers trace with the messages; embedding and rerank
# calls with the traced call ``trace_model_call`` bound.
_RETRYING_FILES = [(path, "record_retried_attempt") for path in sorted(_PROVIDERS_DIR.glob("*_llm.py"))] + [
    (_ENGINE_DIR / name, "record_retried_model_attempt")
    for name in ("remote_retry.py", "embeddings.py", "cross_encoder.py")
]


def test_every_retry_leaves_a_span():
    """Every attempt that is retried must be traced before the retry (#6624, #6630).

    Only the final failure reaches the wrapper's error span, so an attempt retried on its
    own (a timeout, a dropped connection, a 429/5xx, a reply that did not parse) was a gap
    in the trace, and a billed one's tokens were charged to whichever span came next. The
    scan covers every branch of every retry loop, so a new branch cannot skip it: each
    ``continue``, backoff ``sleep`` or self-call in a retry loop needs the record call
    before it on its path.
    """
    checked = 0
    for path, record in _RETRYING_FILES:
        for loop in ast.walk(ast.parse(path.read_text())):
            if not _is_retry_loop(loop):
                continue
            missed = _unrecorded_retries(loop.body, record)  # type: ignore[attr-defined]
            assert not missed, f"{path.name}: lines {missed} retry an attempt without {record}"
            checked += 1
    assert checked >= 15, f"only {checked} retry loops found — the scan is broken"
