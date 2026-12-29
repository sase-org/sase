"""Handler for ``sase pipe '<prompt>'``."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from sase.agent.pending_handoff_write import PendingHandoffError, handoff_guard
from sase.config import get_max_agent_pipe_chain
from sase.output import console, error_console
from sase.plan_chain import (
    PLAN_CHAIN_CODER_SUFFIX,
    PLAN_CHAIN_COMMIT_SUFFIX,
    PLAN_CHAIN_EPIC_SUFFIX,
    PLAN_CHAIN_ESCALATION_SUFFIX,
    PLAN_CHAIN_GATE_SUFFIX,
    PLAN_CHAIN_MONITOR_SUFFIX,
    PLAN_CHAIN_PLAN_SUFFIX,
    canonical_plan_chain_suffix,
)

_STAGED_MESSAGE = (
    "Staged pipe handoff. Nothing starts until this turn ends; "
    "finish with `/sase_final`."
)

_PIPE_JSON_SCHEMA_VERSION = 1
_PIPE_NAME_TOKEN_RE = re.compile(r"^[A-Za-z0-9_]+$")
_RESERVED_PIPE_NAME_TOKENS = frozenset(
    {
        PLAN_CHAIN_PLAN_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_CODER_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_EPIC_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_COMMIT_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_MONITOR_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_GATE_SUFFIX.removeprefix("--"),
        PLAN_CHAIN_ESCALATION_SUFFIX.removeprefix("--"),
    }
)
_OUTSIDE_AGENT_MESSAGE = "`sase pipe` is only available inside a sase agent"
_BORDER_STYLE = "#5FAFFF"
_LITERAL_PROMPT_ADVICE = (
    "The successor reads the prompt as literal text, so tags, macros, and "
    "directives in it do nothing. Route with --model, --name, and --fresh, write "
    "the instructions out directly, or put the token in backticks to mention it."
)


class _PipeCommandError(ValueError):
    """Raised when ``sase pipe`` cannot start a hand-off."""


@dataclass(frozen=True)
class _SuccessorPreview:
    """The name a ``--name`` successor is expected to get at adoption."""

    name: str
    #: The plain ``<session>--<token>`` name, set only when it is taken.
    taken: str | None = None


def _preview_named_successor(
    name_token: str,
    *,
    meta: dict[str, Any],
    artifacts_dir: str,
) -> _SuccessorPreview | None:
    """Return the successor name the host would choose now, reserving nothing.

    ``None`` means the lookup could not answer. The host repeats it at adoption,
    so a missing preview never blocks staging.
    """
    from sase.agent.named_successor import resolve_named_successor_plan
    from sase.axe.run_agent_exec_names import session_and_member_suffix
    from sase.turns.settlement import project_name_from_artifacts_dir

    try:
        name = meta.get("name")
        session = session_and_member_suffix(
            name if isinstance(name, str) else None, meta
        )
        project_name = project_name_from_artifacts_dir(artifacts_dir)
        if session is None or project_name is None:
            return None
        plan = resolve_named_successor_plan(
            session[0], name_token, project_name=project_name
        )
    except Exception:  # noqa: BLE001 - a preview must never block the handoff.
        return None
    plain_suffix = f"--{name_token}"
    return _SuccessorPreview(
        name=plan.agent_name,
        taken=(
            f"{plan.parent_base}{plain_suffix}"
            if plan.role_suffix != plain_suffix
            else None
        ),
    )


def _validate_pipe_name_token(token: str) -> str:
    """Return a validated role token, or raise :class:`_PipeCommandError`."""
    cleaned = token.strip()
    if not cleaned or not _PIPE_NAME_TOKEN_RE.fullmatch(cleaned):
        raise _PipeCommandError(
            f"invalid --name token {token!r}: use letters, digits, or underscore"
        )
    suffix = f"--{cleaned}"
    canonical = canonical_plan_chain_suffix(suffix)
    if canonical is None:
        raise _PipeCommandError(f"invalid --name token {token!r}")
    if cleaned in _RESERVED_PIPE_NAME_TOKENS:
        reserved = ", ".join(sorted(_RESERVED_PIPE_NAME_TOKENS))
        raise _PipeCommandError(
            f"--name {cleaned!r} collides with a reserved suffix ({reserved})"
        )
    return cleaned


def _pipe_depth_from_meta(meta: dict[str, Any] | None) -> int:
    """Return the recorded ``pipe_depth``, treating a missing value as 0."""
    if not meta:
        return 0
    raw = meta.get("pipe_depth")
    if type(raw) is int and raw >= 0:
        return raw
    return 0


def _read_agent_meta(artifacts_dir: str) -> dict[str, Any]:
    """Return ``agent_meta.json`` as a dict, or ``{}`` when unreadable."""
    path = Path(artifacts_dir) / "agent_meta.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _build_pipe_payload(
    *,
    prompt: str,
    reason: str | None,
    model: str | None,
    name_token: str | None,
    fresh: bool,
    pipe_depth: int,
) -> dict[str, Any]:
    """Return the pending-marker payload (timestamp is stamped on write)."""
    return {
        "prompt": prompt,
        "reason": reason,
        "model": model,
        "name_token": name_token,
        "fresh": fresh,
        "pipe_depth": pipe_depth,
    }


def _pipe_handoff_json(
    payload: dict[str, Any],
    *,
    agent_name: str | None,
    max_chain: int,
    preview: _SuccessorPreview | None,
) -> dict[str, Any]:
    """Machine-readable summary printed with the staged handoff.

    ``name`` is the requested token. ``successor`` is the full name expected
    for it, or null when no name was requested or the preview is unavailable.
    """
    return {
        "schema_version": _PIPE_JSON_SCHEMA_VERSION,
        "command": "pipe",
        "agent": agent_name,
        "prompt": payload["prompt"],
        "reason": payload.get("reason"),
        "model": payload.get("model"),
        "name": payload.get("name_token"),
        "successor": preview.name if preview is not None else None,
        "fresh": bool(payload.get("fresh")),
        "pipe_depth": payload["pipe_depth"],
        "next_pipe_depth": payload["pipe_depth"] + 1,
        "max_agent_pipe_chain": max_chain,
    }


def _render_pipe_summary(
    payload: dict[str, Any],
    *,
    agent_name: str | None,
    max_chain: int,
    preview: _SuccessorPreview | None,
) -> Text:
    """Rich hand-off summary matching the monitor command surface."""
    text = Text()
    text.append("This stages the handoff.\n", style="bold yellow")
    text.append(
        "The next agent session member starts after this turn completes with the "
        "prompt below.\n\n"
    )
    text.append("from  ", style="dim")
    text.append(agent_name or "(unnamed agent)", style="bold")
    text.append("\n")
    name_token = payload.get("name_token")
    text.append("to    ", style="dim")
    if preview is not None:
        text.append(preview.name, style="bold cyan")
        if preview.taken is not None:
            text.append(f" ({preview.taken} is taken)", style="dim")
    elif isinstance(name_token, str) and name_token:
        text.append(f"<session>--{name_token}", style="bold cyan")
    else:
        text.append("next numbered agent session member", style="bold cyan")
    text.append("\n")
    model = payload.get("model")
    text.append("model ", style="dim")
    text.append(model if isinstance(model, str) and model else "inherit")
    text.append("\n")
    text.append("fresh ", style="dim")
    text.append("yes" if payload.get("fresh") else "no (inherits this chat)")
    text.append("\n")
    reason = payload.get("reason")
    if isinstance(reason, str) and reason:
        text.append("why   ", style="dim")
        text.append(reason)
        text.append("\n")
    text.append("depth ", style="dim")
    text.append(
        f"{payload['pipe_depth'] + 1} / {max_chain}  (config: max_agent_pipe_chain)"
    )
    text.append("\n\n")
    text.append("prompt", style="dim")
    text.append("\n")
    text.append(str(payload["prompt"]))
    return text


def _print_summary(
    payload: dict[str, Any],
    *,
    json_output: bool,
    agent_name: str | None,
    max_chain: int,
    preview: _SuccessorPreview | None,
) -> None:
    if json_output:
        json.dump(
            _pipe_handoff_json(
                payload,
                agent_name=agent_name,
                max_chain=max_chain,
                preview=preview,
            ),
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
    else:
        console.print(
            Panel(
                _render_pipe_summary(
                    payload,
                    agent_name=agent_name,
                    max_chain=max_chain,
                    preview=preview,
                ),
                title="sase pipe",
                border_style=_BORDER_STYLE,
            )
        )
    sys.stdout.flush()


def _fail(message: str, *, code: int = 1) -> NoReturn:
    error_console.print(f"Error: {message}")
    sys.exit(code)


def handle_pipe_command(
    prompt: str,
    *,
    fresh: bool = False,
    json_output: bool = False,
    model: str | None = None,
    name: str | None = None,
    reason: str | None = None,
) -> NoReturn:
    """Hand this agent's turn to the next agent-session member.

    1. Guard: only inside a sase agent, and only one hand-off per turn
    2. Reject an empty prompt, one that opens with launch syntax, a reserved
       ``--name``, or a chain past the bound
    3. Preview the name a ``--name`` successor is expected to get
    4. Reserve the handoff slot and stage the pipe handoff before returning
       successfully.
    5. Print the summary
    """
    try:
        artifacts_dir = handoff_guard(command="sase pipe")
    except PendingHandoffError as exc:
        message = str(exc)
        if message in {"SASE_AGENT is unset", "SASE_ARTIFACTS_DIR is unset"}:
            _fail(_OUTSIDE_AGENT_MESSAGE)
        _fail(message)

    from sase.agent.staged_handoff import (
        StagedHandoffError,
        acquire_staging_reservation,
        release_staging_reservation,
    )

    try:
        reservation_id = acquire_staging_reservation(
            artifacts_dir=artifacts_dir,
            command="sase pipe",
        )
    except StagedHandoffError as exc:
        _fail(str(exc))

    try:
        _handle_pipe_after_guard(
            prompt,
            artifacts_dir=artifacts_dir,
            fresh=fresh,
            json_output=json_output,
            model=model,
            name=name,
            reason=reason,
            reservation_id=reservation_id,
        )
    finally:
        if reservation_id is not None:
            release_staging_reservation(
                reservation_id,
                artifacts_dir=artifacts_dir,
            )


def _refuse_opening_launch_syntax(prompt: str) -> None:
    """Fail if *prompt* opens as if ``sase pipe`` could route or expand it.

    The successor gets the text literally, so the author almost certainly meant
    something else. Launch syntax later in the text is only a mention.
    """
    from sase.macro.opening_syntax import opening_launch_token
    from sase.project_tags import leading_project_tag_cluster

    if leading_project_tag_cluster(prompt) is not None:
        _fail(
            "side-by-side project tags cannot be piped; the next session member is "
            f"one agent in this workspace. {_LITERAL_PROMPT_ADVICE}"
        )
    token = opening_launch_token(prompt)
    if token is not None:
        first_line = token.splitlines()[0]
        token = first_line if token == first_line else f"{first_line}…"
        _fail(
            f"the prompt opens with launch syntax: {escape(token)}\n"
            f"{_LITERAL_PROMPT_ADVICE}"
        )


def _handle_pipe_after_guard(
    prompt: str,
    *,
    artifacts_dir: str,
    fresh: bool,
    json_output: bool,
    model: str | None,
    name: str | None,
    reason: str | None,
    reservation_id: str,
) -> NoReturn:
    """Validate, stage, and print after the one-handoff reservation."""
    if not prompt.strip():
        _fail("prompt must not be empty")
    _refuse_opening_launch_syntax(prompt)

    name_token: str | None = None
    if name is not None and name.strip():
        try:
            name_token = _validate_pipe_name_token(name)
        except _PipeCommandError as exc:
            _fail(str(exc))

    meta = _read_agent_meta(artifacts_dir)
    current_depth = _pipe_depth_from_meta(meta)
    max_chain = get_max_agent_pipe_chain()
    next_depth = current_depth + 1
    if next_depth > max_chain:
        _fail(
            f"next link would exceed max_agent_pipe_chain={max_chain} "
            f"(chain length reached: {current_depth})"
        )

    model_value = model.strip() if isinstance(model, str) and model.strip() else None
    reason_value = (
        reason.strip() if isinstance(reason, str) and reason.strip() else None
    )
    payload = _build_pipe_payload(
        prompt=prompt,
        reason=reason_value,
        model=model_value,
        name_token=name_token,
        fresh=bool(fresh),
        pipe_depth=current_depth,
    )
    agent_name = meta.get("name") if isinstance(meta.get("name"), str) else None
    preview = (
        _preview_named_successor(name_token, meta=meta, artifacts_dir=artifacts_dir)
        if name_token is not None
        else None
    )

    from sase.agent.staged_handoff import (
        StagedHandoffError,
        build_pipe_staged_record,
        write_staged_handoff,
    )

    try:
        write_staged_handoff(
            build_pipe_staged_record(payload=payload),
            artifacts_dir=artifacts_dir,
            command="sase pipe",
            reservation_id=reservation_id,
        )
    except StagedHandoffError as exc:
        _fail(str(exc))
    _print_summary(
        payload,
        json_output=json_output,
        agent_name=agent_name,
        max_chain=max_chain,
        preview=preview,
    )
    if json_output:
        print(_STAGED_MESSAGE, file=sys.stderr)
    else:
        console.print(_STAGED_MESSAGE)
    sys.exit(0)
