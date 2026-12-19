"""Tests for the validated Rust snippet session facade."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from sase.core import snippet_session_facade as facade


def test_snippet_session_facade_round_trips_through_real_binding() -> None:
    plan = facade.plan_rich_snippet_expansion(
        "foo $1 bar $2 baz $3 buz",
        "",
        indent_continuation_lines=True,
    )
    assert plan.text == "foo  bar  baz  buz"
    assert [(s.index, s.location, s.length) for s in plan.stops] == [
        (1, 4, 0),
        (2, 9, 0),
        (3, 14, 0),
        (0, 18, 0),
    ]

    result = facade.expand_rich_snippet_session(
        facade.empty_snippet_session(),
        range_start=0,
        range_end=len(plan.text),
        stops=plan.stops,
    )
    assert result.cursor_offset == 4
    assert result.state.is_active

    result = facade.advance_snippet_session(result.state)
    assert result.cursor_offset == 9

    with pytest.raises(FrozenInstanceError):
        result.state.index = 0  # type: ignore[misc]


def test_snippet_session_facade_drives_nested_resume_through_real_binding() -> None:
    outer = facade.expand_rich_snippet_session(
        facade.empty_snippet_session(),
        range_start=0,
        range_end=20,
        stops=facade.plan_rich_snippet_expansion(
            "foo $1 bar $2 baz $3 buz",
            "",
            indent_continuation_lines=False,
        ).stops,
    )
    at_second = facade.advance_snippet_session(outer.state)
    inner = facade.expand_rich_snippet_session(
        at_second.state,
        range_start=9,
        range_end=9,
        stops=facade.plan_rich_snippet_expansion(
            " $1 x$0",
            "",
            indent_continuation_lines=False,
        ).stops,
    )

    assert inner.cursor_offset == 10
    assert facade.advance_snippet_session(inner.state).cursor_offset == 12
    resumed = facade.advance_snippet_session(
        facade.advance_snippet_session(inner.state).state
    )
    assert resumed.cursor_offset == 14


def test_apply_snippet_session_event_forwards_typed_state_and_event(
    monkeypatch,
) -> None:
    calls: list[tuple[dict[str, object], dict[str, object]]] = []
    state = facade.SnippetSessionState(
        stops=(facade._SnippetStop(offset=2, session=0),),
        index=0,
        sessions=(facade._SnippetSpan(id=0, start=0, end=4),),
        next_session_id=1,
    )

    def binding(
        state_payload: dict[str, object],
        event_payload: dict[str, object],
    ) -> dict[str, object]:
        calls.append((state_payload, event_payload))
        return {
            "state": state_payload,
            "cursor_offset": 2,
            "text": None,
            "tabstop_offsets": [],
        }

    monkeypatch.setattr(
        facade,
        "require_rust_binding",
        lambda name: binding if name == "apply_snippet_session_event" else None,
    )

    result = facade._apply_snippet_session_event(state, {"kind": "advance"})

    assert calls == [(state.to_wire(), {"kind": "advance"})]
    assert result.cursor_offset == 2
    assert result.state == state


@pytest.mark.parametrize(
    ("payload", "exception", "match"),
    [
        ([], TypeError, "non-mapping top-level payload"),
        (
            {
                "state": [],
                "cursor_offset": None,
                "text": None,
                "tabstop_offsets": [],
            },
            TypeError,
            "'state' must be a mapping",
        ),
        (
            {
                "state": {
                    "schema_version": 2,
                    "stops": [],
                    "index": 0,
                    "sessions": [],
                    "next_session_id": 0,
                },
                "cursor_offset": None,
                "text": None,
                "tabstop_offsets": [],
            },
            ValueError,
            "unsupported schema_version",
        ),
        (
            {
                "state": {
                    "schema_version": 1,
                    "stops": [],
                    "index": 1,
                    "sessions": [],
                    "next_session_id": 0,
                },
                "cursor_offset": None,
                "text": None,
                "tabstop_offsets": [],
            },
            ValueError,
            "inactive snippet session state must use index 0",
        ),
        (
            {
                "state": {
                    "schema_version": 1,
                    "stops": [{"offset": 1, "session": 7}],
                    "index": 0,
                    "sessions": [{"id": 0, "start": 0, "end": 2}],
                    "next_session_id": 1,
                },
                "cursor_offset": None,
                "text": None,
                "tabstop_offsets": [],
            },
            ValueError,
            "stop references missing session 7",
        ),
        (
            {
                "state": {
                    "schema_version": 1,
                    "stops": [],
                    "index": 0,
                    "sessions": [],
                    "next_session_id": 0,
                },
                "cursor_offset": "1",
                "text": None,
                "tabstop_offsets": [],
            },
            TypeError,
            "'cursor_offset' must be an integer",
        ),
        (
            {
                "state": {
                    "schema_version": 1,
                    "stops": [],
                    "index": 0,
                    "sessions": [],
                    "next_session_id": 0,
                },
                "cursor_offset": None,
                "text": 1,
                "tabstop_offsets": [],
            },
            TypeError,
            "'text' must be a string or None",
        ),
        (
            {
                "state": {
                    "schema_version": 1,
                    "stops": [],
                    "index": 0,
                    "sessions": [],
                    "next_session_id": 0,
                },
                "cursor_offset": None,
                "text": None,
                "tabstop_offsets": ["1"],
            },
            TypeError,
            "'tabstop_offsets\\[0\\]' must be an integer",
        ),
    ],
)
def test_snippet_session_facade_rejects_malformed_payloads(
    monkeypatch,
    payload: object,
    exception: type[Exception],
    match: str,
) -> None:
    def binding(_state: object, _event: object) -> object:
        return payload

    monkeypatch.setattr(
        facade,
        "require_rust_binding",
        lambda _name: binding,
    )

    with pytest.raises(exception, match=match):
        facade.advance_snippet_session(facade.empty_snippet_session())


def test_plan_rich_snippet_expansion_includes_variables_only_when_non_empty(
    monkeypatch,
) -> None:
    events: list[dict[str, object]] = []

    def binding(
        state_payload: object,
        event_payload: dict[str, object],
    ) -> object:
        events.append(event_payload)
        return {
            "state": facade.empty_snippet_session().to_wire(),
            "cursor_offset": None,
            "text": "x",
            "tabstop_offsets": [],
            "stops": [],
        }

    monkeypatch.setattr(
        facade,
        "require_rust_binding",
        lambda _name: binding,
    )

    facade.plan_rich_snippet_expansion(
        "the #{project}-$1 bead",
        "",
        indent_continuation_lines=False,
        variables={"project": "sase"},
    )
    assert events[-1]["variables"] == {"project": "sase"}

    facade.plan_rich_snippet_expansion(
        "the #{project}-$1 bead",
        "",
        indent_continuation_lines=False,
    )
    assert "variables" not in events[-1]

    facade.plan_rich_snippet_expansion(
        "the #{project}-$1 bead",
        "",
        indent_continuation_lines=False,
        variables={},
    )
    assert "variables" not in events[-1]


def test_plan_rich_snippet_expansion_substitutes_variables_through_real_binding() -> (
    None
):
    plan = facade.plan_rich_snippet_expansion(
        "the #{project}-$1 bead",
        "",
        indent_continuation_lines=False,
        variables={"project": "sase"},
    )
    assert plan.text == "the sase- bead"
    assert [(s.index, s.location, s.length) for s in plan.stops] == [
        (1, 9, 0),
        (0, 14, 0),
    ]


def test_plan_event_rejects_missing_text(monkeypatch) -> None:
    payload: dict[str, Any] = {
        "state": facade.empty_snippet_session().to_wire(),
        "cursor_offset": None,
        "text": None,
        "tabstop_offsets": [],
        "stops": [],
    }

    monkeypatch.setattr(
        facade,
        "require_rust_binding",
        lambda _name: lambda _state, _event: payload,
    )

    with pytest.raises(ValueError, match="plan_rich event returned no text"):
        facade.plan_rich_snippet_expansion(
            "x",
            "",
            indent_continuation_lines=False,
        )


def test_rich_snippet_session_facade_preserves_default_stop_lengths() -> None:
    plan = facade.plan_rich_snippet_expansion(
        "hello ${1:world} to ${2:friend}!$0",
        "",
        indent_continuation_lines=False,
    )
    assert plan.text == "hello world to friend!"
    assert [(s.index, s.location, s.length) for s in plan.stops] == [
        (1, 6, 5),
        (2, 15, 6),
        (0, 22, 0),
    ]

    expanded = facade.expand_rich_snippet_session(
        facade.empty_snippet_session(),
        range_start=0,
        range_end=len("greet"),
        stops=plan.stops,
    )
    assert expanded.cursor_offset == 6
    assert expanded.cursor_length == 5

    second = facade.advance_snippet_session(expanded.state)
    assert second.cursor_offset == 15
    assert second.cursor_length == 6

    third = facade.advance_snippet_session(second.state)
    assert third.cursor_offset == 22
    assert third.cursor_length == 0

    retreated = facade.retreat_snippet_session(third.state)
    assert retreated.cursor_offset == 15
    assert retreated.cursor_length == 6


def test_expand_rich_stopless_preserves_outer_state_and_omits_cursor_target() -> None:
    point_outer = facade.expand_rich_snippet_session(
        facade.empty_snippet_session(),
        range_start=0,
        range_end=15,
        stops=facade.plan_rich_snippet_expansion(
            "foo $1 bar $2",
            "",
            indent_continuation_lines=False,
        ).stops,
    )
    point_nested = facade.expand_rich_snippet_session(
        point_outer.state,
        range_start=6,
        range_end=10,
        stops=(),
    )
    assert point_nested.cursor_offset is None
    assert point_nested.cursor_length is None
    assert point_nested.state == point_outer.state
    assert facade.advance_snippet_session(point_nested.state).cursor_offset == 9

    default_outer = facade.expand_rich_snippet_session(
        facade.empty_snippet_session(),
        range_start=0,
        range_end=22,
        stops=facade.plan_rich_snippet_expansion(
            "hello ${1:world} to ${2:friend}!$0",
            "",
            indent_continuation_lines=False,
        ).stops,
    )
    default_nested = facade.expand_rich_snippet_session(
        default_outer.state,
        range_start=12,
        range_end=14,
        stops=(),
    )
    assert default_nested.cursor_offset is None
    assert default_nested.cursor_length is None
    assert default_nested.state == default_outer.state
    next_stop = facade.advance_snippet_session(default_nested.state)
    assert next_stop.cursor_offset == 15
    assert next_stop.cursor_length == 6

    outside = facade.expand_rich_snippet_session(
        default_outer.state,
        range_start=30,
        range_end=35,
        stops=(),
    )
    assert outside.cursor_offset is None
    assert outside.cursor_length is None
    assert outside.state == facade.empty_snippet_session()
