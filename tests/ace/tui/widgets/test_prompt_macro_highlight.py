"""Tests for live macro syntax highlighting in ``PromptTextArea``."""

from __future__ import annotations

from unittest.mock import patch

from rich.color import Color
from rich.style import Style

from sase.ace.tui.widgets._jinja_highlight import _MAX_OVERLAY_LINES
from sase.ace.tui.widgets._vim_search import find_search_matches
from sase.ace.tui.widgets._macro_syntax_highlight import derive_argument_color
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
from sase.ace.tui.widgets.macro_arg_assist import MacroAssistEntry

from ._completion_helpers import CompletionTestApp


def _highlight_names(ta: PromptTextArea) -> list[str]:
    return [name for row in ta._highlights.values() for *_range, name in row]


def _highlight_parts(ta: PromptTextArea, text: str) -> list[tuple[str, str]]:
    return [
        (text[start:end], name)
        for row, spans in ta._highlights.items()
        for start, end, name in spans
        if row == 0
    ]


def _skill_entry(name: str = "sase_plan") -> MacroAssistEntry:
    return MacroAssistEntry(
        name=f"skill/{name}",
        skill_name=name,
        insertion=f"#skill/{name}",
        reference_prefix="#",
        kind="macro",
        input_signature=None,
        inputs=(),
        content_preview=None,
        is_skill=True,
    )


def _seed_entries(
    ta: PromptTextArea,
    entries: list[MacroAssistEntry],
    *,
    project: str | None = None,
) -> None:
    ta._macro_arg_assist_entries_by_project[project] = entries


async def test_macro_highlight_overlay_marks_spans_and_registers_styles(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "sase.macro.highlight._get_macro_argument_spans_binding",
        lambda: None,
    )
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        _seed_entries(ta, [_skill_entry()], project="sase")
        ta.load_text("#git:sase %auto #pr:my_change %m:opus use /sase_plan\n---")
        ta._build_highlight_map()

        names = _highlight_names(ta)
        for name in (
            "macro.invocation",
            "macro.invocation_arg",
            "macro.directive",
            "macro.directive_arg",
            "macro.separator",
            "macro.skill",
        ):
            assert name in names
            assert name in ta._theme.syntax_styles

        styles = ta._theme.syntax_styles
        assert styles["macro.invocation"].color == Color.parse(
            app.current_theme.success
        )
        assert styles["macro.directive"].color == Color.parse(app.current_theme.warning)
        assert styles["macro.invocation_arg"].color != styles["macro.invocation"].color
        assert styles["macro.directive_arg"].color != styles["macro.directive"].color
        assert styles["macro.skill"].bold is True
        assert styles["macro.skill"].color not in {
            styles["macro.invocation"].color,
            styles["macro.directive"].color,
        }


async def test_macro_highlight_overlay_marks_core_argument_roles(
    monkeypatch,
) -> None:
    text = "#foo(alpha=1, enabled=true)"

    def byte_span(start: int, end: int) -> tuple[int, int]:
        return len(text[:start].encode()), len(text[:end].encode())

    def raw(start: int, end: int, role: str, validity: str = "ok") -> dict[str, object]:
        start_byte, end_byte = byte_span(start, end)
        return {
            "start": start_byte,
            "end": end_byte,
            "role": role,
            "validity": validity,
            "source": "macro",
            "call_name": "foo",
        }

    def fake_binding(
        passed_text: str,
        entries: list[dict[str, object]] | None = None,
    ) -> list[dict[str, object]]:
        assert passed_text == text
        assert entries is None
        return [
            raw(4, 5, "arg_delimiter"),
            raw(5, 10, "arg_key", "unknown_key"),
            raw(10, 11, "arg_assign"),
            raw(11, 12, "arg_value_number"),
            raw(12, 13, "arg_delimiter"),
            raw(14, 21, "arg_key"),
            raw(21, 22, "arg_assign"),
            raw(22, 26, "arg_value_bool"),
            raw(26, 27, "arg_delimiter"),
        ]

    monkeypatch.setattr(
        "sase.macro.highlight._get_macro_argument_spans_binding",
        lambda: fake_binding,
    )

    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text(text)
        ta._build_highlight_map()

        names = _highlight_names(ta)
        for name in (
            "macro.arg_delimiter",
            "macro.arg_key.invalid",
            "macro.arg_assign",
            "macro.arg_value_number",
            "macro.arg_value_bool",
        ):
            assert name in names
            assert name in ta._theme.syntax_styles

        styles = ta._theme.syntax_styles
        assert styles["macro.arg_key.invalid"].underline is True
        assert styles["macro.arg_value_number"].color != styles["macro.arg_key"].color


async def test_model_aliases_preserve_macro_argument_roles_in_prompt() -> None:
    text = "+dev #research_swarm(lead_model=@xxlarge,gemini=true,image=true,image_model=codex/gpt-6.3-astra)::"
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text(text)
        ta._build_highlight_map()

        parts = _highlight_parts(ta, text)
        names = [name for _, name in parts]
        assert not any(name.startswith("artifact_ref.") for name in names)
        assert ("@xxlarge", "macro.arg_value") in parts
        assert ("codex/gpt-6.3-astra", "macro.arg_value") in parts
        assert parts.count(("true", "macro.arg_value_bool")) == 2
        assert "macro.arg_key" in names
        assert "macro.arg_assign" in names
        assert (
            ")",
            "macro.arg_delimiter",
        ) in parts
        assert ("::", "macro.arg_delimiter") in parts


async def test_compact_macro_args_keep_macro_and_artifact_highlights() -> None:
    text = "#foo(lead_model=@xxlarge,doc=@plans:a.md,image=true)::"
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta._artifact_ref_known_kinds_by_project[None] = frozenset({"plans", "plan"})
        ta.load_text(text)
        ta._build_highlight_map()

        parts = _highlight_parts(ta, text)
        assert ("@xxlarge", "macro.arg_value") in parts
        assert ("true", "macro.arg_value_bool") in parts
        assert ("plans", "artifact_ref.kind") in parts
        assert ("a.md", "artifact_ref.payload") in parts


def test_derive_argument_color_is_theme_adaptive() -> None:
    assert (
        derive_argument_color(
            "#66800B",
            foreground="#FFFCF0",
            background="#100F0F",
        )
        == "#A3B166"
    )
    assert (
        derive_argument_color(
            "#66800B",
            foreground=None,
            background="#FFFCF0",
        )
        == "#3D4C06"
    )


def test_derive_argument_color_preserves_missing_base() -> None:
    assert (
        derive_argument_color(
            "",
            foreground="#FFFCF0",
            background="#100F0F",
        )
        == ""
    )
    assert (
        derive_argument_color(
            None,
            foreground="#FFFCF0",
            background="#100F0F",
        )
        is None
    )


def test_skill_accent_color_is_pinned_for_flexoki() -> None:
    assert (
        derive_argument_color(
            "#9B76C8",
            foreground="#FFFCF0",
            background="#100F0F",
        )
        == "#C3ABD8"
    )


async def test_macro_overlay_coexists_with_jinja_alt_and_search() -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("%{ %m:opus | slow=plain} {{ root }} #gh:sase")
        spans = find_search_matches(ta.text, "%m")
        ta._set_search_highlights(spans, current_index=0)
        ta._build_highlight_map()

        names = _highlight_names(ta)
        assert "macro.directive" in names
        assert "macro.invocation" in names
        assert "jinja.delimiter" in names
        assert "jinja.variable" in names
        assert "search.current" in names
        assert "alt.delimiter" in names
        assert "alt.separator" in names
        assert "alt.branch_name" in names

        # Overlay build order keeps persistent macro/alt syntax below search.
        assert names.index("macro.directive") < names.index("search.current")
        assert names.index("alt.delimiter") < names.index("search.current")

        styles = ta._theme.syntax_styles
        for family in ("macro.", "jinja.", "search.", "alt."):
            assert any(name.startswith(family) for name in styles)


async def test_macro_overlay_skips_fences_and_disabled_regions() -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text(
            "```\n#fenced %auto\n```\n"
            "%macros_enabled:false\n#disabled %m:opus\n"
            "%macros_enabled:true\nplain"
        )
        ta._build_highlight_map()

        assert not any(name.startswith("macro.") for name in _highlight_names(ta))


async def test_macro_overlay_skips_large_buffers() -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#foo %auto\n" * (_MAX_OVERLAY_LINES + 1))
        ta._build_highlight_map()

        assert not any(name.startswith("macro.") for name in _highlight_names(ta))


async def test_macro_skill_overlay_cold_catalog_defers_without_sync_build() -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        with patch(
            "sase.ace.tui.widgets.prompt_text_area.build_macro_assist_entries"
        ) as build:
            ta.load_text("use /sase_plan")
            ta._build_highlight_map()

        build.assert_not_called()
        assert "macro.skill" not in _highlight_names(ta)


async def test_macro_skill_names_are_memoized_by_warm_catalog_identity() -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        entries = [_skill_entry()]
        _seed_entries(ta, entries)

        first = ta._get_warm_macro_skill_names()
        second = ta._get_warm_macro_skill_names()
        assert second is first

        _seed_entries(ta, [_skill_entry("sase_repo")])
        assert ta._get_warm_macro_skill_names() == frozenset({"sase_repo"})


async def test_macro_overlay_reregisters_after_app_theme_switch() -> None:
    app = CompletionTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        sentinel = Style(color="red")
        ta._theme.syntax_styles["macro.skill"] = sentinel

        app.theme = "textual-light"
        await pilot.pause()

        after = ta._theme.syntax_styles["macro.skill"]
        assert after.color == Color.parse("#996319")
        assert after.bold is True
        assert after != sentinel


def _warm_tag_catalog(monkeypatch, *pairs: tuple[str, str | None]) -> None:
    """Point the editor tag spans at fake ``(key, accent)`` targets."""
    from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget

    catalog = ProjectTagCatalog(
        targets=tuple(
            ProjectTagTarget(
                key=key,
                name=key,
                tag=f"+{key}",
                workflow_type="gh",
                accent=accent,
            )
            for key, accent in pairs
        ),
        accent_palette=(),
    )
    monkeypatch.setattr(
        "sase.project_tags.catalog.peek_project_tag_catalog",
        lambda: catalog,
    )


async def test_macro_overlay_styles_project_tags_with_accents(
    monkeypatch,
) -> None:
    from sase.project_accents import PROJECT_ACCENTS

    accent = PROJECT_ACCENTS[2]
    _warm_tag_catalog(monkeypatch, ("sase", accent))
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("+sase fix the bug")
        ta._build_highlight_map()

        names = _highlight_names(ta)
        assert f"project_tag.sigil.{2}" in names
        assert f"project_tag.name.{2}" in names

        styles = ta._theme.syntax_styles
        sigil = styles["project_tag.sigil.2"]
        name = styles["project_tag.name.2"]
        assert sigil.color == Color.parse(accent)
        assert sigil.dim is True
        assert name.color == Color.parse(accent)
        assert name.bold is True


async def test_macro_overlay_styles_unknown_tags_and_neutral_accents(
    monkeypatch,
) -> None:
    _warm_tag_catalog(monkeypatch, ("home", None))
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("+home check\n+ssae typo")
        ta._build_highlight_map()

        names = _highlight_names(ta)
        assert "project_tag.sigil.neutral" in names
        assert "project_tag.name.neutral" in names
        assert "project_tag.unknown" in names

        styles = ta._theme.syntax_styles
        assert styles["project_tag.unknown"].underline is True


async def test_macro_overlay_tokenizer_failure_is_fail_open(monkeypatch) -> None:
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#foo remains visible")

        def _raise(_text: str, *, known_skills: frozenset[str]):
            del known_skills
            raise RuntimeError("boom")

        monkeypatch.setattr(
            "sase.macro.highlight.macro_inspect.tokenize",
            _raise,
        )
        ta._build_highlight_map()

        assert ta.text == "#foo remains visible"
        assert not any(name.startswith("macro.") for name in _highlight_names(ta))
