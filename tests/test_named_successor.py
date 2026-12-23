"""``--name`` successors take the first free number of their role.

Every case resolves over a real artifact tree, index, and name registry.
"""

from __future__ import annotations

import pytest

from sase.agent import _agent_session_attach_resolution as resolution
from sase.agent import named_successor
from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    AgentSessionAttachLaunchPlan,
)
from tests.test_dynamic_agent_session_attach_exact import (
    PROJECT,
    MakeAgent,
    _agent,  # noqa: F401 - registers the shared ``agent`` fixture.
    _index,
    _session,
)


def _occupy(agent: MakeAgent, *names: str, project: str = PROJECT) -> None:
    for number, name in enumerate(names):
        agent(f"202607020101{number:02d}", name, project=project)


def _resolve(
    session: str, token: str = "review", *, reserved: tuple[str, ...] = ()
) -> AgentSessionAttachLaunchPlan:
    return named_successor.resolve_named_successor_plan(
        session, token, project_name=PROJECT, reserved_suffixes=reserved
    )


@pytest.fixture(name="attempts")
def _attempts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every suffix handed to the real attach resolver."""
    suffixes: list[str] = []
    resolve = resolution.resolve_agent_session_attach_plan

    def _recorded(
        directive: AgentSessionAttachDirective, **kwargs: object
    ) -> AgentSessionAttachLaunchPlan:
        suffixes.append(directive.suffix)
        return resolve(directive, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(resolution, "resolve_agent_session_attach_plan", _recorded)
    return suffixes


@pytest.mark.parametrize(
    ("occupied", "reserved", "suffix"),
    [
        ((), (), "--review"),
        (("foo--review",), (), "--review_2"),
        (("foo--review", "foo--review_2"), (), "--review_3"),
        ((), ("--review",), "--review_2"),
        (("foo--review_2",), ("--review",), "--review_3"),
        (("foo--review",), ("--review_2",), "--review_3"),
        # A gap is reused: the lookup wants a free name, not the highest number.
        (("foo--review", "foo--review_3"), (), "--review_2"),
    ],
)
def test_first_free_number_is_chosen(
    agent: MakeAgent,
    occupied: tuple[str, ...],
    reserved: tuple[str, ...],
    suffix: str,
) -> None:
    _session(agent)
    _occupy(agent, *occupied)
    _index()

    plan = _resolve("foo", reserved=reserved)

    assert (plan.agent_name, plan.role_suffix) == (f"foo{suffix}", suffix)
    assert plan.parent_base == "foo"


def test_numbers_stay_decimal_past_nine(agent: MakeAgent) -> None:
    _session(agent)
    _occupy(agent, "foo--review", *(f"foo--review_{n}" for n in range(2, 10)))
    _index()

    assert _resolve("foo").agent_name == "foo--review_10"


def test_name_owned_by_another_project_is_taken(agent: MakeAgent) -> None:
    _session(agent)
    _occupy(agent, "foo--review", project="other")
    _index()

    assert _resolve("foo").agent_name == "foo--review_2"


@pytest.mark.parametrize("session", ["foo", "solo"])
def test_suffix_reserved_for_the_original_parent_is_numbered(
    agent: MakeAgent, attempts: list[str], session: str
) -> None:
    """``--0`` belongs to the parent, renamed already (foo) or not yet (solo)."""
    _session(agent)
    agent("20260701010104", "solo")
    _index()

    assert _resolve(session, "0").agent_name == f"{session}--0_2"
    assert attempts == ["--0", "--0_2"]


def test_missing_parent_fails_without_retrying(
    agent: MakeAgent, attempts: list[str]
) -> None:
    _session(agent)
    _index()

    with pytest.raises(AgentSessionAttachError, match="was not found") as exc_info:
        _resolve("nobody")

    assert exc_info.value.taken_name is None
    assert attempts == ["--review"]


def test_blocked_parent_rename_fails_without_retrying(
    agent: MakeAgent, attempts: list[str]
) -> None:
    """No number helps while the parent itself cannot become ``solo--0``."""
    agent("20260701010101", "solo")
    _occupy(agent, "solo--0", project="other")
    _index()

    with pytest.raises(AgentSessionAttachError, match="original session") as exc_info:
        _resolve("solo")

    assert exc_info.value.reason == "name_taken"
    assert exc_info.value.taken_name is None
    assert attempts == ["--review"]


def test_retries_are_bounded(
    agent: MakeAgent, attempts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(named_successor, "_MAX_ROLE_NUMBER", 3)
    _session(agent)
    _occupy(agent, "foo--review", "foo--review_2", "foo--review_3")
    _index()

    with pytest.raises(AgentSessionAttachError, match="up to number 3") as exc_info:
        _resolve("foo")

    assert exc_info.value.reason == "name_taken"
    assert attempts == ["--review", "--review_2", "--review_3"]
