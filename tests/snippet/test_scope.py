"""Tests for Snipstop scope inference and plain-word capability badges."""

from __future__ import annotations

import pytest

from sase.snippet.models import (
    SnippetEntry,
    SnippetRelations,
    SnippetSourceContribution,
)
from sase.snippet.scope import infer_default_snippet_scope, snippet_capability_badge


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("plain text", "global"),
        ("line one\nline two", "sase"),
        ("```text\n#demo\nline two\n```", "global"),
        ("path/#{project}/demo", "sase"),
        ("hello ${1:world}$0", "global"),
        ("call #[other_snip]", "global"),
        ("# Markdown Heading", "global"),
        ("50% done and issue #123", "global"),
        ("{{ var }} in body", "sase"),
        ("{% if flag %}yes{% endif %}", "sase"),
        ("%m:codex review this", "sase"),
        ("%wait", "sase"),
        ("%{opt_a | opt_b}", "sase"),
        ("#review(topic=foo)", "sase"),
        ("use #{project} macro", "sase"),
    ],
)
def test_infer_default_snippet_scope(body: str, expected: str) -> None:
    assert infer_default_snippet_scope(body) == expected


def test_infer_default_snippet_scope_checks_composed_body() -> None:
    assert infer_default_snippet_scope("#[demo]", "one\ntwo") == "sase"
    assert (
        infer_default_snippet_scope(
            "#[helper]",
            composed_template="%m:sonnet hello",
        )
        == "sase"
    )


def _entry(
    *,
    kind: str = "user",
    scope: str = "global",
    capture_eligible: bool = True,
    capture_field_count: int = 0,
    capture_omission_reason: str | None = None,
) -> SnippetEntry:
    return SnippetEntry(
        trigger="demo",
        raw_template="body",
        composed_template="body",
        origin=SnippetSourceContribution(
            trigger="demo",
            template="body",
            kind=kind,  # type: ignore[arg-type]
            path="/tmp/snippets.yml",
            display_path="~/.config/snipstop/snippets.yml",
            writable=kind != "macro",
        ),
        aliases=(),
        contributions=(),
        relations=SnippetRelations((), (), ()),
        diagnostics=(),
        scope=scope,
        capture_eligible=capture_eligible,
        capture_field_count=capture_field_count,
        capture_omission_reason=capture_omission_reason,
    )


def test_capability_badges_cover_all_plain_word_labels() -> None:
    assert (
        snippet_capability_badge(_entry(kind="macro", scope="sase"))
        == "Macro · read only"
    )
    assert (
        snippet_capability_badge(
            _entry(
                scope="sase", capture_eligible=False, capture_omission_reason="scoped"
            )
        )
        == "SASE only"
    )
    assert (
        snippet_capability_badge(
            _entry(
                scope="global",
                capture_eligible=False,
                capture_omission_reason="multiline",
            )
        )
        == "Global · Capture skips multiple lines"
    )
    assert (
        snippet_capability_badge(_entry(scope="global", capture_field_count=0))
        == "Capture ✓"
    )
    assert (
        snippet_capability_badge(_entry(scope="global", capture_field_count=1))
        == "Capture ✓ · 1 field"
    )
    assert (
        snippet_capability_badge(_entry(scope="global", capture_field_count=3))
        == "Capture ✓ · 3 fields"
    )
