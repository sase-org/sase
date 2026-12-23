"""Clan-container Enter-on-agent delegation to a lone stopped member."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from sase.ace.tui.actions.agents._agent_enter_models import CLAN_EMPTY_MESSAGE
from sase.ace.tui.actions.agents._agent_enter_targets import (
    enter_action_label_for_targets,
)
from sase.ace.tui.actions.agents._display_detail_footer import AgentFooterDisplayMixin
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent

from ._agent_enter_targets_helpers import (
    _EnterApp,
    _agent_session,
    _gate_row,
    _matching_action_data,
    _notification,
    _resolve,
    _sources,
)
from ._agent_unread_helpers import make_agent

_CLAN = "testclan"
_GEN = "20260918010101"


def _clan_member(
    name: str,
    status: str = "DONE",
    *,
    suffix: str,
) -> Agent:
    return replace(
        make_agent(name=name, status=status, raw_suffix=suffix),
        agent_clan=_CLAN,
        agent_clan_generation=_GEN,
    )


def _clan_container(members: list[Agent]) -> Agent:
    container = replace(
        make_agent(name=_CLAN, raw_suffix=_GEN),
        is_clan_container=True,
        agent_clan=_CLAN,
        agent_clan_generation=_GEN,
    )
    container.runtime_children = list(members)
    return container


def test_clan_session_plus_done_members_delegates_to_session() -> None:
    gate = _gate_row("010101", notification_id="n-sudo")
    session = _agent_session(members=[gate])
    session.agent_clan = _CLAN
    session.agent_clan_generation = _GEN
    session.status_bucket = "Stopped"
    done_a = _clan_member("done-a", "DONE", suffix="20260918020202")
    done_b = _clan_member("done-b", "DONE", suffix="20260918030303")
    clan = _clan_container([session, done_a, done_b])
    notifications = [
        _notification("n-sudo", "SudoRequest", action_data=_matching_action_data(gate))
    ]

    expected = _resolve(session, notifications)
    resolution = _resolve(clan, notifications)

    assert resolution.targets == expected.targets
    assert resolution.scope_title == expected.scope_title
    assert resolution.subject_identity == session.identity
    assert resolution.empty_message is None


def test_clan_lone_question_member_yields_question_marker() -> None:
    member = _clan_member("~", "QUESTION", suffix="20260918020202")
    clan = _clan_container([member])
    resolution = _resolve(clan)

    assert "question_marker" in _sources(resolution)
    assert resolution.scope_title == _resolve(member).scope_title
    assert resolution.subject_identity == member.identity


def test_clan_zero_stopped_members_keeps_empty_message() -> None:
    running = _clan_member("run", "RUNNING", suffix="20260918020202")
    done = _clan_member("done", "DONE", suffix="20260918030303")
    clan = _clan_container([running, done])
    resolution = _resolve(clan)

    assert resolution.targets == ()
    assert resolution.empty_message == CLAN_EMPTY_MESSAGE
    assert resolution.subject_identity is None


def test_clan_two_stopped_members_keeps_empty_message() -> None:
    first = _clan_member("~", "QUESTION", suffix="20260918020202")
    second = _clan_member("plan", "PLAN", suffix="20260918030303")
    clan = _clan_container([first, second])
    resolution = _resolve(clan)

    assert resolution.targets == ()
    assert resolution.empty_message == CLAN_EMPTY_MESSAGE
    assert resolution.subject_identity is None


def test_clan_duplicate_identity_still_delegates() -> None:
    member = _clan_member("~", "QUESTION", suffix="20260918020202")
    clan = _clan_container([member, member])
    resolution = _resolve(clan)

    assert "question_marker" in _sources(resolution)
    assert resolution.subject_identity == member.identity


def test_clan_lone_stopped_member_with_no_targets_keeps_empty_message() -> None:
    member = _clan_member("~", "PLAN", suffix="20260918020202")
    clan = _clan_container([member])
    resolution = _resolve(clan)

    assert resolution.targets == ()
    assert resolution.empty_message == CLAN_EMPTY_MESSAGE
    assert resolution.subject_identity is None
    assert _resolve(member).targets == ()


def test_clan_stopped_member_plus_running_sibling_still_delegates() -> None:
    stopped = _clan_member("~", "QUESTION", suffix="20260918020202")
    running = _clan_member("run", "RUNNING", suffix="20260918030303")
    clan = _clan_container([stopped, running])
    resolution = _resolve(clan)

    assert "question_marker" in _sources(resolution)
    assert resolution.subject_identity == stopped.identity


def test_clan_stopped_outsider_is_ignored() -> None:
    stopped = _clan_member("~", "QUESTION", suffix="20260918020202")
    other_clan = replace(
        make_agent(name="other.q", status="QUESTION", raw_suffix="other"),
        agent_clan="otherclan",
        agent_clan_generation=_GEN,
    )
    wrong_generation = replace(
        make_agent(name="old.q", status="QUESTION", raw_suffix="oldq"),
        agent_clan=_CLAN,
        agent_clan_generation="old-generation",
    )
    clan = _clan_container([stopped, other_clan, wrong_generation])
    resolution = _resolve(clan)

    assert "question_marker" in _sources(resolution)
    assert resolution.subject_identity == stopped.identity


def test_clan_dispatch_question_marker_uses_member_identity() -> None:
    member = _clan_member("~", "QUESTION", suffix="20260918020202")
    clan = _clan_container([member])
    app = _EnterApp(agents=[clan, member])
    app._dispatch_agent_enter_resolution(clan, app._agent_enter_resolution(clan))
    assert app.marker_calls == [member]


def test_clan_dispatch_chooser_titles_and_re_resolves_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member = _clan_member("worker", "PLAN", suffix="20260918020202")
    notification = _notification(
        "n-plan", "PlanApproval", action_data=_matching_action_data(member)
    )
    clan = _clan_container([member])
    app = _EnterApp(notifications=[notification], agents=[clan, member])
    captured: dict[str, Any] = {}

    def _push_screen(modal: Any, callback: Any) -> None:
        captured["title"] = modal._title_text
        captured["callback"] = callback

    app.push_screen = _push_screen  # type: ignore[method-assign]
    dispatched: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_dispatch.open_notification_action",
        lambda _app, note: dispatched.append(note.id) or True,
    )

    resolution = app._agent_enter_resolution(clan)
    assert len(resolution.targets) >= 2
    gate = next(target for target in resolution.targets if target.kind == "gate")
    app._dispatch_agent_enter_resolution(clan, resolution)

    assert captured["title"] == f"Act on {resolution.scope_title}"
    assert resolution.scope_title == _resolve(member, [notification]).scope_title
    captured["callback"](gate.key)
    assert dispatched == ["n-plan"]


def test_projected_clan_enter_recovers_its_hijacked_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hijacked = _clan_member("worker", "HIJACKED", suffix="20260918020202")
    running = _clan_member("run", "RUNNING", suffix="20260918030303")
    clan, *members = project_clan_tree([hijacked, running])
    assert clan.is_clan_container
    assert clan.status == "HIJACKED"

    resolution = _resolve(clan)
    assert [target.kind for target in resolution.targets] == ["hijack"]
    assert resolution.targets[0].row_identity == hijacked.identity
    assert resolution.subject_identity == hijacked.identity
    assert resolution == replace(_resolve(hijacked), subject_identity=hijacked.identity)

    opened: list[Agent] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._hijack_recovery_panel.open_hijack_recovery_panel",
        lambda _app, agent: opened.append(agent),
    )
    app = _EnterApp(agents=[clan, *members])
    app._dispatch_agent_enter_resolution(clan, app._agent_enter_resolution(clan))
    assert opened == [hijacked]


def test_projected_clan_with_two_hijacked_members_offers_no_recovery() -> None:
    clan, *_ = project_clan_tree(
        [
            _clan_member("first", "HIJACKED", suffix="20260918020202"),
            _clan_member("second", "HIJACKED", suffix="20260918030303"),
        ]
    )
    assert clan.status == "HIJACKED"
    assert clan.status_display_source is None

    resolution = _resolve(clan)

    assert resolution.targets == ()
    assert resolution.empty_message == CLAN_EMPTY_MESSAGE
    assert enter_action_label_for_targets(resolution.targets) is None


class _FooterApp(AgentFooterDisplayMixin, _EnterApp):
    """Smallest app that can compute the footer's Enter hint."""

    current_tab = "agents"
    current_attempt_number = None
    _current_group_key = None

    def __init__(self, agents: list[Agent]) -> None:
        super().__init__(agents=agents)
        self._marked_agents = set()

    def _agent_panel_index(self) -> SimpleNamespace:
        return SimpleNamespace(completed_count=0)

    def _selected_agent_neighbor_count(self, _agent: Agent | None) -> int:
        return 0

    def _selected_agent_tmux_choice_count(self, _agent: Agent | None) -> int:
        return 0

    def enter_hint(self, agent: Agent) -> str | None:
        hints: list[str | None] = []
        footer = SimpleNamespace(
            update_agent_bindings=lambda _agent, **kwargs: hints.append(
                kwargs["enter_action_label"]
            )
        )
        detail = SimpleNamespace(llm_calls_detail_level=0)
        self._apply_agent_footer_update(detail, footer, agent)  # type: ignore[arg-type]
        assert len(hints) == 1
        return hints[0]


def test_footer_enter_hint_follows_the_clans_resolved_targets() -> None:
    first = _clan_member("first", "HIJACKED", suffix="20260918020202")
    second = _clan_member("second", "HIJACKED", suffix="20260918030303")
    running = _clan_member("run", "RUNNING", suffix="20260918040404")

    lone = project_clan_tree([first, running])
    assert lone[0].status == "HIJACKED"
    assert _FooterApp(lone).enter_hint(lone[0]) == "recover agent"
    assert _FooterApp(lone).enter_hint(first) == "recover"

    both = project_clan_tree([first, second])
    assert both[0].status == "HIJACKED"
    assert _FooterApp(both).enter_hint(both[0]) is None
