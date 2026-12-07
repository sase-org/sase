"""Content conversion tests for ``tools/blog_import``."""

from __future__ import annotations

from pathlib import Path

from tests._blog_import_helpers import (
    TOOL_PATH,
    convert,
    make_docs,
    issue_text,
    load_tool,
    vault,
)


def test_tool_script_is_executable() -> None:
    assert TOOL_PATH.exists()
    assert TOOL_PATH.stat().st_mode & 0o111


def test_passthrough_frontmatter_and_dropped_bob_keys(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\n"
        "title: Hello\n"
        "slug: hello\n"
        "summary: A short description.\n"
        "parent: '[[sase_blog]]'\n"
        "type: '[[prose]]'\n"
        "created: 2026-10-15T15:10:41-04:00\n"
        "section_numbers: true\n"
        "template: none\n"
        "extracted_foo: drop-me\n"
        "links:\n"
        "  - https://sase.sh/start/\n"
        "---\n"
        "\n"
        "Preamble.\n"
        "\n"
        "## Section\n"
        "\n"
        "Body.\n",
    )
    result = convert(tool, note, docs)
    assert result.structural == []
    assert result.content == []
    assert "title: Hello" in result.markdown
    assert "slug: hello" in result.markdown
    assert "description: A short description." in result.markdown
    assert "authors:" in result.markdown
    assert "- bryan" in result.markdown
    assert "parent:" not in result.markdown
    assert "extracted_foo" not in result.markdown
    assert "https://sase.sh/start/" in result.markdown
    assert "date: 2026-12-06" in result.markdown


def test_unknown_frontmatter_key_is_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nslugg: typo\nsummary: S\n---\n\nHi.\n",
    )
    result = convert(tool, note, docs)
    text = issue_text(result.structural)
    assert "slugg" in text
    assert any(issue.line == 4 for issue in result.structural)


def test_missing_title_and_slug_are_content_gates(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(tmp_path, "---\nsummary: S\n---\n\nHello.\n")
    draft = convert(tool, note, docs, mode="draft")
    assert draft.structural == []
    assert any("missing title" in issue.message for issue in draft.content)
    assert any("missing slug" in issue.message for issue in draft.content)
    assert draft.slug == "untitled"
    assert "title: Untitled" in draft.markdown
    publish = convert(tool, note, docs, mode="publish")
    assert publish.blocks_publish


def test_section_numbers_stripped(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "## 1. What is SASE?\n\n"
        "### 1.1 Prompt language\n\n"
        "#### 1.1.1 Nested\n\n"
        "Words.\n",
    )
    result = convert(tool, note, docs)
    assert "## What is SASE?" in result.markdown
    assert "### Prompt language" in result.markdown
    assert "#### Nested" in result.markdown
    assert "## 1." not in result.markdown


def test_section_number_grammar_matches_bob_prose(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: grammar\nsummary: S\n---\n\n"
        "### 1.1. Title\n\n"
        "## 2024. Year in review\n\n"
        "## 1. 1.5 million users\n\n"
        "#### 1.1.1 Deep\n",
    )
    result = convert(tool, note, docs)
    assert result.invariant_diff is None
    assert "### Title" in result.markdown
    assert "## 2024. Year in review" in result.markdown
    assert "2024" in result.markdown
    assert "## 1.5 million users" in result.markdown
    assert "#### Deep" in result.markdown


def test_zettel_arrows_dropped(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Keep this.\n"
        "→ [[sase_blog_zettel/foo|Inspired by the SASE Paper]]\n"
        "Still here.\n",
    )
    result = convert(tool, note, docs)
    assert "Keep this." in result.markdown
    assert "Still here." in result.markdown
    assert "sase_blog_zettel" not in result.markdown
    assert "Inspired by the SASE Paper" not in result.markdown


def test_comments_and_block_ids_stripped(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Visible %%hidden comment%% text ^block-id\n",
    )
    result = convert(tool, note, docs)
    assert "Visible" in result.markdown
    assert "text" in result.markdown
    assert "hidden comment" not in result.markdown
    assert "block-id" not in result.markdown


def test_markdown_footnotes_pass_through(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nClaim.[^1]\n\n[^1]: Source.\n",
    )
    result = convert(tool, note, docs)
    assert result.structural == []
    assert "[^1]" in result.markdown
    assert "[^1]: Source." in result.markdown


def test_unmatched_footnote_is_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nClaim.[^1]\n",
    )
    result = convert(tool, note, docs)
    text = issue_text(result.structural)
    assert "unmatched footnote ref" in text
    assert any(issue.line for issue in result.structural)


def test_todo_verify_next_are_content_gates(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "TODO finish this\n"
        "[VERIFY: count]\n"
        "NEXT: ship it\n",
    )
    result = convert(tool, note, docs, mode="draft")
    messages = {issue.message for issue in result.content}
    assert "TODO" in messages
    assert "[VERIFY: marker" in messages
    assert "NEXT:" in messages
    assert not result.structural


def test_pseudo_footnotes_match_real_note_shapes(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "SASE[1] is a meta-harness[2].\n"
        "(1): TODO: pronunciation\n"
        "(a): TODO: links\n"
        "[1]: leftover\n",
    )
    result = convert(tool, note, docs, mode="draft")
    text = issue_text(result.content)
    assert "pseudo-footnote marker" in text
    assert "pseudo-footnote definition" in text
    lines = {issue.line for issue in result.content}
    assert lines


def test_remaining_wikilink_is_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nSee [[secret]].\n",
    )
    result = convert(tool, note, docs)
    assert any("wikilink" in issue.message for issue in result.structural)


def test_relative_link_is_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n[x](../other.md)\n",
    )
    result = convert(tool, note, docs)
    assert any("relative link" in issue.message for issue in result.structural)


def test_absolute_https_link_kept(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n[Start](https://sase.sh/start/)\n",
    )
    result = convert(tool, note, docs)
    assert result.structural == []
    assert "https://sase.sh/start/" in result.markdown


def test_callout_and_collapsible_convert(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "> [!note] Remember\n"
        "> Admonitions convert.\n"
        "\n"
        "> [!tip]- Peek\n"
        "> Hidden body.\n"
        "\n"
        "> [!warning]+ Open\n"
        "> Shown body.\n",
    )
    result = convert(tool, note, docs)
    assert '!!! note "Remember"' in result.markdown
    assert "    Admonitions convert." in result.markdown
    assert '??? tip "Peek"' in result.markdown
    assert "    Hidden body." in result.markdown
    assert '???+ warning "Open"' in result.markdown


def test_unknown_and_summary_callouts_are_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "> [!summary] Nope\n"
        "> Secret.\n"
        "\n"
        "> [!custom] Nope\n"
        "> Body.\n",
    )
    result = convert(tool, note, docs)
    text = issue_text(result.structural)
    assert "section-summary callout" in text
    assert "unknown callout type" in text


def test_highlight_inline_field_mermaid_html_are_structural(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "==highlight==\n"
        "[status:: open]\n"
        "```mermaid\nflowchart LR\nA-->B\n```\n"
        "<div>raw</div>\n",
    )
    result = convert(tool, note, docs)
    text = issue_text(result.structural)
    assert "highlight" in text
    assert "inline field" in text
    assert "mermaid" in text
    assert "raw HTML" in text


def test_code_is_not_scanned_for_content_gates(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "```python\nTODO = 1\nprint('[[wiki]]')\n```\n"
        "And `TODO` inline.\n",
    )
    result = convert(tool, note, docs)
    assert result.content == []
    assert result.structural == []
    assert "TODO = 1" in result.markdown
