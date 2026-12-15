"""Agents-row ``⊘ no commit`` chip and prompt-panel detail line."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_commit_expectation import (
    COMMIT_EXPECTATION_LOUD_STYLE,
    COMMIT_EXPECTATION_QUIET_STYLE,
    AgentCommitExpectation,
)
from sase.ace.tui.widgets._agent_list_render_agent import (
    cached_format_agent_option,
    format_agent_option,
)
from sase.ace.tui.widgets._agent_list_render_cache import AgentRenderCache
from sase.ace.tui.widgets.prompt_panel._agent_display_header import (
    build_header_text,
)
from sase.ace.tui.widgets.prompt_panel._identity_header_compact import (
    build_agent_compact_lines,
    build_commit_expectation_header_callout,
)

from ._agent_display_helpers import make_agent
from ._agent_list_monitor_rows_helpers import style_at

DETAIL = "waiting on approval to run the migration against prod"
_NOW = datetime(2026, 12, 15, 12, 0, 0)

BLOCKED = AgentCommitExpectation(
    status="explained",
    loud=True,
    summary=f"NO COMMIT (blocked): {DETAIL}",
    reason_kind="blocked",
    detail=DETAIL,
)
ALREADY_DONE = AgentCommitExpectation(
    status="explained",
    loud=False,
    summary=f"NO COMMIT (already_done): {DETAIL}",
    reason_kind="already_done",
    detail=DETAIL,
)
UNEXPLAINED = AgentCommitExpectation(
    status="unexplained",
    loud=True,
    summary="NO COMMIT (unexplained): ended at --mon stopped",
    cause="ended at --mon stopped",
)
MET = AgentCommitExpectation(
    status="met", loud=False, summary="commit expectation met: 1 commit"
)


def _done_agent(view: AgentCommitExpectation | None) -> Agent:
    agent = make_agent(
        agent_name="coder",
        status="DONE",
        stop_time=datetime(2026, 12, 15, 11, 0, 0),
    )
    agent.commit_expectation = view
    return agent


def _row(agent: Agent) -> str:
    left, _suffix, _option_id = format_agent_option(
        agent, 0, is_selected=False, now=_NOW
    )
    return left.plain


@pytest.mark.parametrize(
    ("view", "label", "style"),
    [
        (BLOCKED, "⊘ no commit: blocked", COMMIT_EXPECTATION_LOUD_STYLE),
        (UNEXPLAINED, "⊘ no commit: unexplained", COMMIT_EXPECTATION_LOUD_STYLE),
        (ALREADY_DONE, "⊘ no commit: already done", COMMIT_EXPECTATION_QUIET_STYLE),
    ],
)
def test_row_chip_follows_the_settled_status(
    view: AgentCommitExpectation, label: str, style: str
) -> None:
    left, _suffix, _option_id = format_agent_option(
        _done_agent(view), 0, is_selected=False, now=_NOW
    )
    assert label in left.plain
    assert left.plain.index(label) > left.plain.index("(DONE)")
    assert style_at(left, left.plain.index(label)) == style


@pytest.mark.parametrize("view", [None, MET])
def test_committing_and_unstamped_rows_show_no_chip(
    view: AgentCommitExpectation | None,
) -> None:
    assert "⊘" not in _row(_done_agent(view))


def test_render_cache_rekeys_when_the_record_settles() -> None:
    cache = AgentRenderCache()
    agent = _done_agent(None)
    first, _suffix, _option_id = cached_format_agent_option(
        cache, agent, 0, is_selected=False, now=_NOW
    )
    assert "⊘" not in first.plain

    agent.commit_expectation = UNEXPLAINED
    second, _suffix, _option_id = cached_format_agent_option(
        cache, agent, 0, is_selected=False, now=_NOW
    )
    assert "⊘ no commit: unexplained" in second.plain


def test_header_callout_shows_the_detail_line() -> None:
    callout = build_commit_expectation_header_callout(_done_agent(BLOCKED))
    assert callout is not None
    assert callout.plain == f"⊘ NO COMMIT (blocked): {DETAIL}"
    assert str(callout.style) == COMMIT_EXPECTATION_LOUD_STYLE

    assert build_commit_expectation_header_callout(_done_agent(MET)) is None
    assert build_commit_expectation_header_callout(_done_agent(None)) is None


def test_compact_identity_header_carries_the_detail_line() -> None:
    rendered = build_agent_compact_lines(agent=_done_agent(UNEXPLAINED))
    assert "⊘ NO COMMIT (unexplained): ended at --mon stopped" in rendered.plain

    quiet = build_agent_compact_lines(agent=_done_agent(None))
    assert "NO COMMIT" not in quiet.plain


@pytest.mark.parametrize("detach_identity", [False, True])
def test_header_detail_line_sits_above_output_variables(
    detach_identity: bool,
) -> None:
    agent = _done_agent(ALREADY_DONE)
    agent.output_variables = {"NO_COMMIT_REASON": f"already_done: {DETAIL}"}

    header, _syntax = build_header_text(
        agent, cheap=True, detach_identity=detach_identity
    )
    line = f"⊘ NO COMMIT (already_done): {DETAIL}"
    body = header.plain
    if detach_identity:
        identity = header.identity_header
        assert identity is not None
        assert line in identity.expanded.plain
        assert line in identity.compact.plain
        assert line not in body
    else:
        assert line in body
        assert body.index(line) < body.index("OUTPUT VARIABLES")
