"""Find every place in ``src/sase`` that can send a stop signal."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

#: Methods and functions that deliver a signal, whatever they are called on.
_SENDER_NAMES = frozenset(
    {
        "kill",
        "killpg",
        "terminate",
        "send_signal",
        "pidfd_send",
        "pidfd_send_signal",
        "pthread_kill",
        "raise_signal",
    }
)
#: Where a kill function is kept to be called later, as in ``self._kill(...)``.
_KEPT_SENDERS = frozenset({"_kill", "_killpg"})
#: The raw functions, which may also be handed to someone else to call.
_RAW_SENDERS = frozenset({"kill", "killpg"})
#: SASE's own functions that signal an agent or a supervisor for their caller.
#: They save no request themselves, so each caller is a sender too.
_ENGINES = frozenset(
    {
        "escalate_user_kill_in_background",
        "execute_scope_sweep",
        "spawn_prepared_agent_process",  # Rust stops the child if its claim fails.
        "terminate_agent_processes",
        "terminate_supervisor",
    }
)
_KILL_COMMANDS = frozenset({"kill", "killall", "pkill"})
_SYSTEMCTL_STOPS = frozenset({"kill", "restart", "stop"})

#: Parsing all of SASE is slow, and few files have any of these words.
_WORTH_PARSING = (*_SENDER_NAMES, *_ENGINES, "systemctl")


def scan_sources(root: Path = SRC / "sase") -> Counter[str]:
    """Count the senders per ``path::function`` under *root*."""
    found: Counter[str] = Counter()
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if not any(word in source for word in _WORTH_PARSING):
            continue
        relative = path.relative_to(root).as_posix()
        tree = ast.parse(source)
        found.update(f"{relative}::{name}" for name in scan_module(tree))
    return found


def scan_module(tree: ast.Module) -> Iterator[str]:
    """Yield the enclosing function's name once for each sender in *tree*."""
    yield from _scan(tree, ())


def _scan(node: ast.AST, scope: tuple[str, ...]) -> Iterator[str]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        inner = (*scope, node.name)
    else:
        inner = scope
    if _is_probe(node):
        # Signal 0 only asks whether the process exists.
        return
    if _is_sender(node):
        yield ".".join(scope) or "<module>"
    if isinstance(node, ast.Call):
        # The callee was just counted; its own parts and the arguments were not.
        if isinstance(node.func, ast.Attribute):
            yield from _scan(node.func.value, inner)
        elif not isinstance(node.func, ast.Name):
            yield from _scan(node.func, inner)
        for child in (*node.args, *node.keywords):
            yield from _scan(child, inner)
        return
    for child in ast.iter_child_nodes(node):
        yield from _scan(child, inner)


def _is_probe(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and _name(node.func) in _RAW_SENDERS
        and len(node.args) == 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == 0
    )


def _is_sender(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in _KEPT_SENDERS:
            return isinstance(node.func.value, ast.Name)
        return _name(node.func) in _SENDER_NAMES | _ENGINES
    if isinstance(node, ast.Attribute):
        # Passed on rather than called, for example as a default argument.
        return (
            node.attr in _RAW_SENDERS
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ) or (node.attr in _ENGINES)
    if isinstance(node, ast.Name):
        return node.id in _ENGINES and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.List | ast.Tuple):
        words = [e.value for e in node.elts if isinstance(e, ast.Constant)]
        if words and words[0] in _KILL_COMMANDS and isinstance(node, ast.List):
            return True
        return "systemctl" in words and bool(_SYSTEMCTL_STOPS & set(map(str, words)))
    return False


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None
