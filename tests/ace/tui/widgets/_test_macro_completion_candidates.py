"""Tests for macro completion tokens and candidates.

Private implementation module; import test names from the legacy facade.
"""

from __future__ import annotations

from rich.text import Text

from sase.ace.tui.widgets._prompt_input_bar_completion_rows import (
    append_macro_completion_row,
)
from sase.ace.tui.widgets.macro_arg_assist import (
    MacroAssistEntry,
    build_macro_assist_entries,
)
from sase.ace.tui.widgets.macro_completion import (
    MacroTokenSpan,
    build_macro_completion_candidates,
    extract_macro_token_around_cursor,
    is_macro_like_token,
)

from ._test_macro_completion_helpers import input_hint, macro_entry


def test_macro_like_token_accepts_standalone_marker() -> None:
    assert is_macro_like_token("#foo") is True
    assert is_macro_like_token("#!foo") is True
    assert is_macro_like_token("#!") is True
    assert is_macro_like_token("foo") is False


def test_macro_like_token_accepts_bare_slash_skill_tokens() -> None:
    assert is_macro_like_token("/") is True
    assert is_macro_like_token("/sase_plan") is True
    assert is_macro_like_token("/sase_plan2") is True
    assert is_macro_like_token("/tmp/foo") is False
    assert is_macro_like_token("/sase-plan") is False
    assert is_macro_like_token("foo") is False


def test_extract_macro_token_around_cursor_clamps_to_reference_name() -> None:
    assert extract_macro_token_around_cursor("(see #ss.", 8) == MacroTokenSpan(
        5, 8, "#ss", clamped=True
    )
    assert extract_macro_token_around_cursor("(see #ss.", 9) is None
    assert extract_macro_token_around_cursor("(see #ss", 8) == MacroTokenSpan(
        5, 8, "#ss", clamped=False
    )
    assert extract_macro_token_around_cursor("(#n)", 3) == MacroTokenSpan(
        1, 3, "#n", clamped=False
    )
    assert extract_macro_token_around_cursor("#bd/wo.", 6) == MacroTokenSpan(
        0, 6, "#bd/wo", clamped=True
    )
    assert extract_macro_token_around_cursor("#!sy.", 4) == MacroTokenSpan(
        0, 4, "#!sy", clamped=True
    )
    assert extract_macro_token_around_cursor("#", 1) == MacroTokenSpan(
        0, 1, "#", clamped=False
    )
    assert extract_macro_token_around_cursor("~/foo.py", 5) is None
    assert extract_macro_token_around_cursor(".#ss", 4) is None


def test_clamped_macro_completion_excludes_dotted_names() -> None:
    entry = macro_entry("foo.bar")
    span = extract_macro_token_around_cursor("#foo.b", 4)
    assert span == MacroTokenSpan(0, 4, "#foo", clamped=True)

    clamped, _ = build_macro_completion_candidates(
        span.token,
        entries=[entry],
        inline_reference_only=span.clamped,
    )
    unclamped, _ = build_macro_completion_candidates("#foo", entries=[entry])

    assert clamped == []
    assert [candidate.insertion for candidate in unclamped] == ["#foo.bar"]


def test_macro_completion_uses_kind_aware_insertions() -> None:
    entries = [
        macro_entry("commit"),
        macro_entry("gh", kind="embeddable_workflow"),
        macro_entry("sync", prefix="#!", kind="standalone_workflow"),
    ]
    candidates, shared = build_macro_completion_candidates("#s", entries=entries)

    assert shared == ""
    assert [(c.display, c.insertion, c.name) for c in candidates] == [
        ("#!sync", "#!sync", "sync")
    ]


def test_standalone_marker_filters_to_standalone_workflows() -> None:
    entries = [
        macro_entry("sync", prefix="#!", kind="standalone_workflow"),
        macro_entry("setup"),
        macro_entry("split", prefix="#!", kind="macro"),
        macro_entry("send", kind="embeddable_workflow"),
    ]
    candidates, shared = build_macro_completion_candidates("#!s", entries=entries)

    assert shared == ""
    assert [(c.display, c.insertion, c.name) for c in candidates] == [
        ("#!split", "#!split", "split"),
        ("#!sync", "#!sync", "sync"),
    ]


def test_macro_completion_omits_removed_directory_workflow() -> None:
    candidates, _ = build_macro_completion_candidates(
        "#c",
        entries=build_macro_assist_entries(),
    )
    by_name = {candidate.name: candidate for candidate in candidates}

    assert "cd" not in by_name


def test_macro_candidates_carry_assist_metadata() -> None:
    entry = macro_entry("review", inputs=(input_hint("path", "path"),))
    candidates, _ = build_macro_completion_candidates("#r", entries=[entry])

    assert candidates[0].metadata is entry


def test_slash_skill_completion_filters_to_skills_and_uses_slash_insertions() -> None:
    entries = [
        macro_entry("sase_plan", inputs=(input_hint("topic", "line"),), is_skill=True),
        macro_entry("sase_patches", is_skill=True),
        macro_entry("sase_questions", is_skill=True),
        macro_entry("sase_regular"),
        macro_entry("review", is_skill=True),
    ]
    candidates, shared = build_macro_completion_candidates(
        "/sase_",
        entries=entries,
    )

    assert shared == ""
    assert [(c.display, c.insertion, c.name) for c in candidates] == [
        ("/sase_patches", "/sase_patches", "sase_patches"),
        ("/sase_plan", "/sase_plan", "sase_plan"),
        ("/sase_questions", "/sase_questions", "sase_questions"),
    ]
    assert candidates[1].metadata is entries[0]


def test_slash_skill_completion_finds_packaged_sase_skills() -> None:
    candidates, _ = build_macro_completion_candidates(
        "/sase_",
        entries=build_macro_assist_entries(),
    )
    by_name = {candidate.name: candidate for candidate in candidates}

    assert "sase_plan" in by_name
    assert "sase_patches" in by_name
    assert "sase_questions" in by_name
    assert by_name["sase_plan"].display == "/sase_plan"
    assert by_name["sase_plan"].insertion == "/sase_plan"
    assert by_name["sase_plan"].metadata.is_skill is True


def test_both_reference_forms_resolve_the_same_source_definition() -> None:
    entry = macro_entry(
        "sase_plan", inputs=(input_hint("topic", "line"),), is_skill=True
    )
    entries = [entry]

    hash_candidates, _ = build_macro_completion_candidates(
        "#skill/sase_pl",
        entries=entries,
    )
    slash_candidates, _ = build_macro_completion_candidates(
        "/sase_pl",
        entries=entries,
    )

    assert [c.insertion for c in hash_candidates] == ["#skill/sase_plan"]
    assert [c.insertion for c in slash_candidates] == ["/sase_plan"]
    # Argument hints come from the metadata entry, so both forms must hand the
    # panel the very same definition.
    assert hash_candidates[0].metadata is entry
    assert slash_candidates[0].metadata is entry


def test_project_qualified_skill_reference_and_slash_share_the_same_source() -> None:
    entry = macro_entry(
        "sase_plan", inputs=(input_hint("topic", "line"),), is_skill=True
    )
    entry = MacroAssistEntry(
        name="app/skill/sase_plan",
        insertion="#app/skill/sase_plan",
        reference_prefix=entry.reference_prefix,
        kind=entry.kind,
        input_signature=entry.input_signature,
        inputs=entry.inputs,
        content_preview=entry.content_preview,
        description=entry.description,
        is_skill=entry.is_skill,
        skill_name=entry.skill_name,
    )

    hash_candidates, _ = build_macro_completion_candidates(
        "#app/skill/sase_pl",
        entries=[entry],
    )
    slash_candidates, _ = build_macro_completion_candidates(
        "/sase_pl",
        entries=[entry],
    )

    assert [c.insertion for c in hash_candidates] == ["#app/skill/sase_plan"]
    assert [c.insertion for c in slash_candidates] == ["/sase_plan"]
    assert hash_candidates[0].metadata is entry
    assert slash_candidates[0].metadata is entry


def test_plural_skill_namespace_does_not_produce_a_compatibility_candidate() -> None:
    entry = macro_entry("sase_plan", is_skill=True)

    candidates, shared = build_macro_completion_candidates(
        "#skills/sase_pl",
        entries=[entry],
    )

    assert candidates == []
    assert shared == ""


def test_reference_row_advertises_the_slash_name_and_the_slash_row_does_not() -> None:
    entry = macro_entry("sase_plan", is_skill=True)
    hash_candidate = build_macro_completion_candidates(
        "#skill/sase_plan",
        entries=[entry],
    )[0][0]
    slash_candidate = build_macro_completion_candidates(
        "/sase_plan",
        entries=[entry],
    )[0][0]

    hash_row = Text()
    append_macro_completion_row(hash_row, hash_candidate, False)
    slash_row = Text()
    append_macro_completion_row(slash_row, slash_candidate, False)

    assert "#skill/sase_plan" in hash_row.plain
    assert "skill" in hash_row.plain
    assert "/sase_plan" in hash_row.plain
    assert slash_row.plain.count("/sase_plan") == 1


def test_slash_skill_completion_extends_shared_prefix() -> None:
    entries = [
        macro_entry("sase_plan", is_skill=True),
        macro_entry("sase_questions", is_skill=True),
        macro_entry("sample", is_skill=True),
    ]
    candidates, shared = build_macro_completion_candidates("/s", entries=entries)

    assert [c.insertion for c in candidates] == [
        "/sample",
        "/sase_plan",
        "/sase_questions",
    ]
    assert shared == "a"
