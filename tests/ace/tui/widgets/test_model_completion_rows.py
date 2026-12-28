"""Rich-row tests for the ``%model`` completion grid."""

from __future__ import annotations

import pytest
from rich.text import Text

from sase.ace.tui.widgets._completion_match_highlight import MATCH_STYLE
from sase.ace.tui.widgets._prompt_input_bar_completion_rows import (
    append_model_completion_row,
    append_model_shortcut_completion_row,
    model_completion_column_widths,
)
from sase.ace.tui.provider_styles import provider_name_style
from sase.ace.tui.widgets.directive_completion import ModelCompletionMetadata
from sase.ace.tui.widgets.file_completion import CompletionCandidate


def _candidate(
    value: str,
    *,
    kind: str = "implicit_alias",
    alias_kind: str = "role",
    provider: str = "",
    provider_display: str = "",
    short_alias: str = "",
    target_provider: str = "claude",
    target_model: str = "opus",
    target_effort: str = "",
    provenance: str = "implicit",
    reference: str = "",
    reference_effort: str = "",
    pool_available: int = 0,
    pool_total: int = 0,
    description: str = "",
    config_source: str = "",
    bucket: str = "",
    advisory_label: str = "",
    advisory_severity: str = "",
    provider_model_count: int = 0,
) -> CompletionCandidate:
    return CompletionCandidate(
        display=value,
        insertion=value,
        is_dir=False,
        name=value,
        metadata=ModelCompletionMetadata(
            value=value,
            kind=kind,
            alias_kind=alias_kind,
            provider=provider,
            provider_display=provider_display,
            short_alias=short_alias,
            target_provider=target_provider,
            target_model=target_model,
            target_effort=target_effort,
            provenance=provenance,
            reference=reference,
            reference_effort=reference_effort,
            pool_available=pool_available,
            pool_total=pool_total,
            description=description,
            config_source=config_source,
            bucket=bucket,
            advisory_label=advisory_label,
            advisory_severity=advisory_severity,
            provider_model_count=provider_model_count,
        ),
    )


def _render(
    candidate: CompletionCandidate,
    *,
    selected: bool = False,
    widths: tuple[int, int] | None = None,
    match_query: str = "",
    available_width: int = 0,
) -> Text:
    text = Text()
    append_model_completion_row(
        text,
        candidate,
        selected,
        widths or model_completion_column_widths([candidate]),
        match_query=match_query,
        available_width=available_width,
    )
    return text


def _render_shortcut(
    candidate: CompletionCandidate,
    *,
    selected: bool = False,
    match_query: str,
    available_width: int = 120,
) -> Text:
    text = Text()
    append_model_shortcut_completion_row(
        text,
        candidate,
        selected,
        model_completion_column_widths([candidate]),
        match_query=match_query,
        available_width=available_width,
    )
    return text


def test_model_completion_row_uses_model_columns_and_styles() -> None:
    candidate = _candidate(
        "claude-fable-5",
        kind="model",
        alias_kind="",
        provider="claude",
        provider_display="Claude",
        short_alias="fable",
        target_provider="",
        target_model="",
        provenance="",
    )

    text = _render(candidate, selected=True)

    assert text.plain.split() == ["claude-fable-5", "model", "Claude", "fable"]
    assert text.spans[0].start == 0
    assert "bold magenta" in str(text.spans[0].style).lower()


def test_provider_completion_row_uses_model_grid_and_provider_style() -> None:
    candidate = _candidate(
        "claude/",
        kind="provider",
        alias_kind="",
        provider="claude",
        provider_display="Claude",
        target_provider="",
        target_model="",
        provenance="",
        description="Claude",
        provider_model_count=2,
    )

    text = _render(candidate, selected=True)
    widths = model_completion_column_widths([candidate])

    assert "claude/" in text.plain
    assert "models" in text.plain
    assert "Claude (2 models)" in text.plain
    assert len("models") <= 7
    assert widths[1] == Text("Claude (2 models)").cell_len
    provider_color = provider_name_style("claude").split()[-1].lower()
    assert provider_color in str(text.spans[0].style).lower()


def test_model_completion_rows_mark_priority_and_backup_routes() -> None:
    provider = _candidate(
        "codex/",
        kind="provider",
        alias_kind="",
        provider="codex",
        provider_display="Codex",
        target_provider="",
        target_model="",
        provenance="priority",
        description="Codex",
        provider_model_count=2,
    )
    model = _candidate(
        "claude-fable-5",
        kind="model",
        alias_kind="",
        provider="claude",
        provider_display="Claude",
        short_alias="fable",
        target_provider="",
        target_model="",
        provenance="backup",
    )

    provider_text = _render(provider)
    model_text = _render(model)

    assert "priority" in provider_text.plain
    assert "backup" in model_text.plain
    assert "soft" not in model_text.plain


@pytest.mark.parametrize(
    ("candidate", "kind_label", "state"),
    [
        (
            _candidate(
                "@medium",
                reference="large",
                reference_effort="high",
            ),
            "role",
            "implicit → @large @ high",
        ),
        (
            _candidate(
                "@medium",
                provenance="configured",
                reference="large",
            ),
            "role",
            "configured → @large",
        ),
        (
            _candidate(
                "@scout",
                alias_kind="user",
                provenance="configured",
                pool_available=2,
                pool_total=3,
            ),
            "custom",
            "configured · pool 2/3",
        ),
        (
            _candidate(
                "@medium",
                target_provider="codex",
                target_model="gpt-6.2-sol",
                provenance="override",
            ),
            "role",
            "override",
        ),
    ],
)
def test_alias_completion_rows_show_kind_target_and_state(
    candidate: CompletionCandidate,
    kind_label: str,
    state: str,
) -> None:
    text = _render(candidate)

    assert kind_label in text.plain
    assert "CLAUDE(opus)" in text.plain or "CODEX(gpt-6.2-sol)" in text.plain
    assert state in text.plain


def test_model_completion_rows_align_state_across_mixed_window() -> None:
    model = _candidate(
        "fable",
        kind="model",
        alias_kind="",
        provider="claude",
        provider_display="Claude",
        short_alias="short",
        target_provider="",
        target_model="",
        provenance="",
    )
    alias = _candidate(
        "@medium",
        target_provider="codex",
        target_model="gpt-6.2-sol",
    )
    widths = model_completion_column_widths([model, alias])

    model_text = _render(model, widths=widths).plain
    alias_text = _render(alias, widths=widths).plain

    assert model_text.index("short") == alias_text.index("implicit")


def test_model_completion_row_ellipsizes_overlong_name() -> None:
    candidate = _candidate("@" + ("very_long_alias_" * 3), alias_kind="user")

    text = _render(candidate)

    assert "…" in text.plain[:30]
    assert "custom" in text.plain


def test_model_alias_shortcut_row_highlights_typed_prefix() -> None:
    candidate = _candidate("@medium", alias_kind="user")

    text = _render(candidate, selected=True, match_query="me")

    assert text.plain.startswith("@medium")
    assert any(
        span.start == 1
        and span.end == 3
        and str(span.style).lower() == MATCH_STYLE.lower()
        for span in text.spans
    )


def test_narrow_paced_alias_keeps_the_model_and_reason_before_the_role() -> None:
    candidate = _candidate("@medium", provenance="paced · stepped up")
    row = _render(candidate, available_width=43)
    assert row.cell_len <= 43
    assert row.plain == "@medium  CLAUDE(opus)  paced · stepped up"
    assert _render(candidate, available_width=24).plain == "@medium  CLAUDE(opus)"


def test_model_alias_shortcut_row_drops_optional_columns_before_name() -> None:
    candidate = _candidate(
        "@observability_super_router_alias_with_extra_segments",
        alias_kind="user",
        target_provider="codex",
        target_model="gpt-6.2-sol",
        provenance="configured",
        pool_available=2,
        pool_total=4,
    )

    text = _render(candidate, match_query="observability", available_width=24)

    assert text.plain.startswith("@observability")
    assert "…" in text.plain
    assert "CODEX" not in text.plain
    assert "configured" not in text.plain


def test_model_completion_row_renders_structured_advisory() -> None:
    candidate = _candidate(
        "muse-contributor-1.1",
        kind="model",
        alias_kind="",
        provider="muse",
        provider_display="Muse",
        short_alias="contrib",
        target_provider="",
        target_model="",
        provenance="",
        description="Muse (contrib) — ⚠ trains on your data",
        advisory_label="trains on your data",
        advisory_severity="warn",
    )

    text = _render(candidate)

    assert "Muse (contrib) —" not in text.plain
    assert "contrib · ⚠ trains on your data" in text.plain


def test_model_shortcut_row_highlights_scoped_provider_and_hint_only() -> None:
    candidate = _candidate(
        "claude/claude-fable-5",
        kind="model",
        alias_kind="",
        provider="claude",
        provider_display="Claude",
        short_alias="fable",
        target_provider="",
        target_model="",
        provenance="",
    )

    text = _render_shortcut(candidate, selected=True, match_query="claude/fa")

    assert text.plain.startswith("claude/claude-fable-5")
    highlighted_ranges = [
        (span.start, span.end)
        for span in text.spans
        if str(span.style).lower() == MATCH_STYLE.lower()
    ]
    assert (0, len("claude")) in highlighted_ranges
    canonical_fa_start = text.plain.index("fable")
    hint_start = text.plain.rindex("fable")
    assert (hint_start, hint_start + len("fa")) in highlighted_ranges
    assert (
        canonical_fa_start,
        canonical_fa_start + len("fa"),
    ) not in highlighted_ranges
