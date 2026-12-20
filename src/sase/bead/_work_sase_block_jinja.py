"""Jinja deferral helpers for single-worker SASE block compilation."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import re
from typing import Any, cast

from jinja2 import TemplateError, nodes

from sase.macro._disabled_regions import (
    protect_disabled_regions,
    unprotect_disabled_regions,
)
from sase.macro._fenced_blocks import protect_fenced_blocks, unprotect_fenced_blocks
from sase.macro.cmdsub_source import GeneratedTextGuard

# Runtime-only variables supplied when the agent actually executes inside the
# runner (`run_agent_exec`). Keep expressions referencing them literal until run
# time instead of failing compile-time StrictUndefined checks.
DEFERRED_RUNTIME_VARS = frozenset(
    {
        "wait",
        "patch_name",
        "cl_name",
        "workspace_num",
        "n",
        "N",
        "agents",
        "wait_chats",
    }
)

_TAG_PREFIX_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\b(.*)$", re.DOTALL)


def shield_deferred_jinja(
    template: str,
    *,
    deferred_vars: set[str],
    guard: GeneratedTextGuard,
    syntax_error_cls: type[Exception],
) -> str:
    """Protect Jinja expressions/control blocks that rely on runtime variables."""
    if "{{" not in template and "{%" not in template:
        return template

    from sase.macro.workflow_executor_utils import create_jinja_env

    fenced: list[str] = []
    protected = protect_fenced_blocks(template, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    env = create_jinja_env()
    try:
        env.parse(protected)
    except TemplateError as exc:
        raise syntax_error_cls(f"Invalid Jinja syntax in SASE block: {exc}") from exc

    active_deferred = set(deferred_vars)
    block_stack: list[tuple[str, bool, set[str]]] = []
    shield_spans: list[tuple[int, int]] = []
    in_raw = False

    for start, end, kind, inner in _iter_jinja_tags(protected):
        if kind == "#":
            continue
        expr = _strip_jinja_ws_markers(inner)
        if in_raw:
            raw_match = _TAG_PREFIX_RE.match(expr) if kind == "{%" else None
            if raw_match is not None and raw_match.group(1) == "endraw":
                in_raw = False
            continue
        scoped_deferred = active_deferred.union(
            *(vars_set for _, _, vars_set in block_stack)
        )
        if kind == "{{":
            if _expr_uses_vars(env, expr, scoped_deferred):
                shield_spans.append((start, end))
            continue

        stmt_match = _TAG_PREFIX_RE.match(expr)
        if stmt_match is None:
            continue
        keyword = stmt_match.group(1)
        if keyword == "raw":
            in_raw = True
            continue
        if keyword == "for":
            iter_vars, target_vars = _inspect_for_stmt(env, expr)
            is_deferred = bool(iter_vars & scoped_deferred)
            added = (set(target_vars) | {"loop"}) if is_deferred else set()
            if is_deferred:
                shield_spans.append((start, end))
            block_stack.append(("for", is_deferred, added))
        elif keyword == "if":
            cond_vars = _inspect_if_stmt(env, expr)
            is_deferred = bool(cond_vars & scoped_deferred)
            if is_deferred:
                shield_spans.append((start, end))
            block_stack.append(("if", is_deferred, set()))
        elif keyword == "elif":
            if block_stack and block_stack[-1][0] == "if":
                if block_stack[-1][1]:
                    shield_spans.append((start, end))
                else:
                    cond_vars = _inspect_if_stmt(env, "if " + expr[4:].lstrip())
                    if cond_vars & scoped_deferred:
                        shield_spans.append((start, end))
        elif keyword == "else":
            if block_stack and block_stack[-1][1]:
                shield_spans.append((start, end))
        elif keyword in ("endif", "endfor", "endwith", "endfilter", "endset"):
            expected_kind = keyword[3:]
            if block_stack and block_stack[-1][0] == expected_kind:
                _, was_deferred, _ = block_stack.pop()
                if was_deferred:
                    shield_spans.append((start, end))
        elif keyword == "set":
            is_block_set, rhs_vars, lhs_vars = _inspect_set_stmt(env, expr)
            if is_block_set:
                block_stack.append(("set", False, set()))
            elif rhs_vars & scoped_deferred:
                shield_spans.append((start, end))
                if block_stack:
                    block_stack[-1][2].update(lhs_vars)
                else:
                    active_deferred.update(lhs_vars)
        elif keyword == "with":
            with_rhs_vars, with_lhs_vars = _inspect_with_stmt(env, expr)
            is_deferred = bool(with_rhs_vars & scoped_deferred)
            added = set(with_lhs_vars) if is_deferred else set()
            if is_deferred:
                shield_spans.append((start, end))
            block_stack.append(("with", is_deferred, added))
        elif keyword == "filter":
            block_stack.append(("filter", False, set()))

    if shield_spans:
        parts: list[str] = []
        cursor = 0
        for start, end in shield_spans:
            parts.append(protected[cursor:start])
            parts.append(guard.wrap(protected[start:end]))
            cursor = end
        parts.append(protected[cursor:])
        protected = "".join(parts)

    restored = unprotect_disabled_regions(protected, disabled)
    return unprotect_fenced_blocks(restored, fenced)


def _iter_jinja_tags(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Yield ``(start, end, kind, inner)`` for top-level Jinja tags in *text*."""
    index = 0
    length = len(text)
    while index < length:
        brace = text.find("{", index)
        if brace == -1 or brace + 1 >= length:
            break
        nxt = text[brace + 1]
        if nxt not in ("{", "%", "#"):
            index = brace + 1
            continue
        closer = "}}" if nxt == "{" else ("%}" if nxt == "%" else "#}")
        cursor = brace + 2
        if nxt == "#":
            end_inner = text.find("#}", cursor)
            if end_inner == -1:
                break
            yield brace, end_inner + 2, "#", text[cursor:end_inner]
            index = end_inner + 2
            continue
        quote: str | None = None
        escaped = False
        found_end = -1
        while cursor < length:
            ch = text[cursor]
            if quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
                cursor += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                cursor += 1
                continue
            if text.startswith(closer, cursor):
                found_end = cursor
                break
            cursor += 1
        if found_end == -1:
            break
        yield (
            brace,
            found_end + 2,
            nxt + nxt if nxt == "{" else "{%",
            text[brace + 2 : found_end],
        )
        index = found_end + 2


def _strip_jinja_ws_markers(inner: str) -> str:
    text = inner.strip()
    if text.startswith(("-", "+")):
        text = text[1:].lstrip()
    if text.endswith(("-", "+")):
        text = text[:-1].rstrip()
    return text


def _collect_load_names(node: nodes.Node) -> set[str]:
    names: set[str] = set()

    def _walk(current: nodes.Node) -> None:
        if isinstance(current, nodes.Name) and current.ctx == "load":
            names.add(current.name)
        for _, child in current.iter_fields():
            if isinstance(child, nodes.Node):
                _walk(child)
            elif isinstance(child, list):
                for item in child:
                    if isinstance(item, nodes.Node):
                        _walk(item)

    _walk(node)
    return names


def _collect_store_names(node: nodes.Node) -> set[str]:
    names: set[str] = set()

    def _walk(current: nodes.Node) -> None:
        if isinstance(current, nodes.Name) and current.ctx == "store":
            names.add(current.name)
        for _, child in current.iter_fields():
            if isinstance(child, nodes.Node):
                _walk(child)
            elif isinstance(child, list):
                for item in child:
                    if isinstance(item, nodes.Node):
                        _walk(item)

    _walk(node)
    return names


def _expr_uses_vars(env: Any, expr: str, candidate_vars: set[str]) -> bool:
    try:
        ast = env.parse("{{ " + expr + " }}")
    except TemplateError:
        return True
    return bool(_collect_load_names(ast) & candidate_vars)


def _inspect_for_stmt(env: Any, expr: str) -> tuple[set[str], set[str]]:
    try:
        ast = env.parse("{% " + expr + " %}{% endfor %}")
    except TemplateError:
        return set(), set()
    stmt = ast.body[0]
    if not isinstance(stmt, nodes.For):
        return set(), set()
    loaded = _collect_load_names(stmt.iter)
    if stmt.test is not None:
        loaded |= _collect_load_names(stmt.test)
    stored = _collect_store_names(stmt.target)
    return loaded, stored


def _inspect_if_stmt(env: Any, expr: str) -> set[str]:
    try:
        ast = env.parse("{% " + expr + " %}{% endif %}")
    except TemplateError:
        return set()
    stmt = ast.body[0]
    if not isinstance(stmt, nodes.If):
        return set()
    return _collect_load_names(stmt.test)


def _inspect_set_stmt(env: Any, expr: str) -> tuple[bool, set[str], set[str]]:
    try:
        ast = env.parse("{% " + expr + " %}")
        stmt = ast.body[0]
        if isinstance(stmt, nodes.Assign):
            return (
                False,
                _collect_load_names(stmt.node),
                _collect_store_names(stmt.target),
            )
    except TemplateError:
        pass
    try:
        env.parse("{% " + expr + " %}{% endset %}")
        return True, set(), set()
    except TemplateError:
        return False, set(), set()


def _inspect_with_stmt(env: Any, expr: str) -> tuple[set[str], set[str]]:
    try:
        ast = env.parse("{% " + expr + " %}{% endwith %}")
    except TemplateError:
        return set(), set()
    stmt = ast.body[0]
    if not isinstance(stmt, nodes.With):
        return set(), set()
    loaded: set[str] = set()
    stored: set[str] = set()
    for target, val in cast(Sequence[tuple[nodes.Node, nodes.Node]], stmt.values):
        stored |= _collect_store_names(target)
        loaded |= _collect_load_names(val)
    return loaded, stored
