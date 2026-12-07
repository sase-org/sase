"""Tests for the vault-to-post converter (``tools/blog_import``)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import shutil
import struct
import subprocess
import sys
import zlib
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "blog_import"
FIXTURE_NOTE = ROOT / "tests" / "fixtures" / "blog_import" / "essay.md"
BUILT_POST_HTML = """<!doctype html>
<html><head>
<meta property="og:image:alt" content="A useful image description">
<meta property="article:author" content="https://github.com/bbugyi200">
</head><body>
<h1>Example post</h1>
<div class="md-author">Bryan Bugyi</div>
</body></html>
"""
BUILT_INDEX_HTML = '<html><body><a href="../posts/example/">Example</a></body></html>'


def _load_tool() -> ModuleType:
    loader = SourceFileLoader("blog_import_tool", str(TOOL_PATH))
    spec = importlib.util.spec_from_file_location(
        "blog_import_tool", TOOL_PATH, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["blog_import_tool"] = module
    spec.loader.exec_module(module)
    return module


def _png_bytes(width: int = 8, height: int = 4) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x11\x22\x33" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _vault(tmp_path: Path, body: str, *, name: str = "note.md") -> Path:
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8")
    note = vault / name
    note.write_text(body, encoding="utf-8")
    return note


def _docs(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    (docs / "blog" / "posts").mkdir(parents=True)
    (docs / "images" / "blog").mkdir(parents=True)
    return docs


def _built_site(
    tmp_path: Path,
    *,
    post_html: str = BUILT_POST_HTML,
    index_html: str = BUILT_INDEX_HTML,
    slug: str = "example",
) -> Path:
    site_dir = tmp_path / "site"
    post_page = site_dir / "blog" / "posts" / slug / "index.html"
    index_page = site_dir / "blog" / "index.html"
    post_page.parent.mkdir(parents=True)
    index_page.parent.mkdir(parents=True, exist_ok=True)
    post_page.write_text(post_html, encoding="utf-8")
    index_page.write_text(index_html, encoding="utf-8")
    return site_dir


def _convert(
    tool: ModuleType,
    note: Path,
    docs: Path,
    *,
    mode: str = "publish",
    prettier: bool = False,
    publish_date: dt.date | None = None,
) -> object:
    return tool.convert_note(
        note,
        docs_dir=docs,
        mode=mode,
        repo_root=ROOT,
        publish_date=publish_date or dt.date(2026, 12, 6),
        prettier=prettier,
    )


def _issue_text(issues: list[object]) -> str:
    return "\n".join(issue.render() for issue in issues)


def test_tool_script_is_executable() -> None:
    assert TOOL_PATH.exists()
    assert TOOL_PATH.stat().st_mode & 0o111


def test_passthrough_frontmatter_and_dropped_bob_keys(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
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
    result = _convert(tool, note, docs)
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
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nslugg: typo\nsummary: S\n---\n\nHi.\n",
    )
    result = _convert(tool, note, docs)
    text = _issue_text(result.structural)
    assert "slugg" in text
    assert any(issue.line == 4 for issue in result.structural)


def test_missing_title_and_slug_are_content_gates(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(tmp_path, "---\nsummary: S\n---\n\nHello.\n")
    draft = _convert(tool, note, docs, mode="draft")
    assert draft.structural == []
    assert any("missing title" in issue.message for issue in draft.content)
    assert any("missing slug" in issue.message for issue in draft.content)
    assert draft.slug == "untitled"
    assert "title: Untitled" in draft.markdown
    publish = _convert(tool, note, docs, mode="publish")
    assert publish.blocks_publish


def test_section_numbers_stripped(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "## 1. What is SASE?\n\n"
        "### 1.1 Prompt language\n\n"
        "#### 1.1.1 Nested\n\n"
        "Words.\n",
    )
    result = _convert(tool, note, docs)
    assert "## What is SASE?" in result.markdown
    assert "### Prompt language" in result.markdown
    assert "#### Nested" in result.markdown
    assert "## 1." not in result.markdown


def test_section_number_grammar_matches_bob_prose(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: grammar\nsummary: S\n---\n\n"
        "### 1.1. Title\n\n"
        "## 2024. Year in review\n\n"
        "## 1. 1.5 million users\n\n"
        "#### 1.1.1 Deep\n",
    )
    result = _convert(tool, note, docs)
    assert result.invariant_diff is None
    assert "### Title" in result.markdown
    assert "## 2024. Year in review" in result.markdown
    assert "2024" in result.markdown
    assert "## 1.5 million users" in result.markdown
    assert "#### Deep" in result.markdown


def test_zettel_arrows_dropped(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Keep this.\n"
        "→ [[sase_blog_zettel/foo|Inspired by the SASE Paper]]\n"
        "Still here.\n",
    )
    result = _convert(tool, note, docs)
    assert "Keep this." in result.markdown
    assert "Still here." in result.markdown
    assert "sase_blog_zettel" not in result.markdown
    assert "Inspired by the SASE Paper" not in result.markdown


def test_comments_and_block_ids_stripped(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Visible %%hidden comment%% text ^block-id\n",
    )
    result = _convert(tool, note, docs)
    assert "Visible" in result.markdown
    assert "text" in result.markdown
    assert "hidden comment" not in result.markdown
    assert "block-id" not in result.markdown


def test_markdown_footnotes_pass_through(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nClaim.[^1]\n\n[^1]: Source.\n",
    )
    result = _convert(tool, note, docs)
    assert result.structural == []
    assert "[^1]" in result.markdown
    assert "[^1]: Source." in result.markdown


def test_unmatched_footnote_is_structural(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nClaim.[^1]\n",
    )
    result = _convert(tool, note, docs)
    text = _issue_text(result.structural)
    assert "unmatched footnote ref" in text
    assert any(issue.line for issue in result.structural)


def test_todo_verify_next_are_content_gates(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "TODO finish this\n"
        "[VERIFY: count]\n"
        "NEXT: ship it\n",
    )
    result = _convert(tool, note, docs, mode="draft")
    messages = {issue.message for issue in result.content}
    assert "TODO" in messages
    assert "[VERIFY: marker" in messages
    assert "NEXT:" in messages
    assert not result.structural


def test_pseudo_footnotes_match_real_note_shapes(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "SASE[1] is a meta-harness[2].\n"
        "(1): TODO: pronunciation\n"
        "(a): TODO: links\n"
        "[1]: leftover\n",
    )
    result = _convert(tool, note, docs, mode="draft")
    text = _issue_text(result.content)
    assert "pseudo-footnote marker" in text
    assert "pseudo-footnote definition" in text
    lines = {issue.line for issue in result.content}
    assert lines  # line numbers are reported


def test_remaining_wikilink_is_structural(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\nSee [[secret]].\n",
    )
    result = _convert(tool, note, docs)
    assert any("wikilink" in issue.message for issue in result.structural)


def test_relative_link_is_structural(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n[x](../other.md)\n",
    )
    result = _convert(tool, note, docs)
    assert any("relative link" in issue.message for issue in result.structural)


def test_absolute_https_link_kept(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n[Start](https://sase.sh/start/)\n",
    )
    result = _convert(tool, note, docs)
    assert result.structural == []
    assert "https://sase.sh/start/" in result.markdown


def test_callout_and_collapsible_convert(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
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
    result = _convert(tool, note, docs)
    assert '!!! note "Remember"' in result.markdown
    assert "    Admonitions convert." in result.markdown
    assert '??? tip "Peek"' in result.markdown
    assert "    Hidden body." in result.markdown
    assert '???+ warning "Open"' in result.markdown


def test_unknown_and_summary_callouts_are_structural(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "> [!summary] Nope\n"
        "> Secret.\n"
        "\n"
        "> [!custom] Nope\n"
        "> Body.\n",
    )
    result = _convert(tool, note, docs)
    text = _issue_text(result.structural)
    assert "section-summary callout" in text
    assert "unknown callout type" in text


def test_highlight_inline_field_mermaid_html_are_structural(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "==highlight==\n"
        "[status:: open]\n"
        "```mermaid\nflowchart LR\nA-->B\n```\n"
        "<div>raw</div>\n",
    )
    result = _convert(tool, note, docs)
    text = _issue_text(result.structural)
    assert "highlight" in text
    assert "inline field" in text
    assert "mermaid" in text
    assert "raw HTML" in text


def test_code_is_not_scanned_for_content_gates(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "```python\nTODO = 1\nprint('[[wiki]]')\n```\n"
        "And `TODO` inline.\n",
    )
    result = _convert(tool, note, docs)
    assert result.content == []
    assert result.structural == []
    assert "TODO = 1" in result.markdown


def test_local_image_is_copied_and_png_dimensions_set(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\n"
        "title: T\n"
        "slug: pictured\n"
        "summary: S\n"
        "image: hero.png\n"
        "image_alt: Hero\n"
        "---\n\n"
        "See ![Hero](hero.png).\n",
    )
    (note.parent / "hero.png").write_bytes(_png_bytes(64, 32))
    result = _convert(tool, note, docs)
    assert result.structural == []
    assert result.content == []
    tool.persist(result)
    copied = docs / "images" / "blog" / "pictured" / "hero.png"
    assert copied.is_file()
    assert "![Hero](../../images/blog/pictured/hero.png)" in result.markdown
    assert "image: images/blog/pictured/hero.png" in result.markdown
    assert "image_width: 64" in result.markdown
    assert "image_height: 32" in result.markdown
    assert "image_alt: Hero" in result.markdown


def test_non_png_image_omits_dimensions(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\n"
        "title: T\n"
        "slug: svg-card\n"
        "summary: S\n"
        "image: icon.svg\n"
        "image_alt: Icon\n"
        "---\n\n"
        "See ![Icon](icon.svg).\n",
    )
    (note.parent / "icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>\n',
        encoding="utf-8",
    )
    result = _convert(tool, note, docs)
    assert result.structural == []
    assert "image: images/blog/svg-card/icon.svg" in result.markdown
    assert "image_width" not in result.markdown
    assert "image_height" not in result.markdown


def test_missing_image_and_empty_alt_and_remote_image(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "![](missing.png)\n"
        "![ok](https://example.com/x.png)\n",
    )
    result = _convert(tool, note, docs)
    text = _issue_text(result.structural)
    assert "empty alt" in text
    assert "missing image" in text
    assert "remote image" in text


def test_excerpt_inserted_before_first_h2(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Lead sentence.\n\n## Later\n\nBody.\n",
    )
    result = _convert(tool, note, docs)
    lead, _, rest = result.markdown.partition("<!-- more -->")
    assert "Lead sentence." in lead
    assert "## Later" in rest
    assert "Generated by tools/blog_import" in result.markdown


def test_existing_more_marker_kept(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Lead.\n\n<!-- more -->\n\n## Later\n",
    )
    result = _convert(tool, note, docs)
    assert result.markdown.count("<!-- more -->") == 1


def test_date_preserved_on_reimport(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: keep-date\nsummary: S\n---\n\nHello.\n",
    )
    first = _convert(tool, note, docs, publish_date=dt.date(2026, 1, 2))
    tool.persist(first)
    second = _convert(tool, note, docs, publish_date=dt.date(2026, 12, 6))
    assert "date: 2026-01-02" in second.markdown
    tool.persist(second)
    third = _convert(tool, note, docs, publish_date=dt.date(2026, 12, 7))
    assert first.markdown == second.markdown or "date: 2026-01-02" in third.markdown
    tool.persist(third)
    assert (
        docs.joinpath("blog/posts/keep-date.md").read_text(encoding="utf-8")
        == third.markdown
    )


def test_idempotent_reimport(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: same\nsummary: S\n---\n\nStable words.\n",
    )
    first = _convert(tool, note, docs, publish_date=dt.date(2026, 5, 1))
    tool.persist(first)
    second = _convert(tool, note, docs, publish_date=dt.date(2026, 5, 1))
    assert first.markdown == second.markdown


def test_word_token_invariant_holds_for_scaffolding(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "Alpha beta.\n"
        "→ [[sase_blog_zettel/x|Dropped Label]]\n"
        "## 1. Gamma\n"
        "Delta %%secret%% epsilon ^bid\n",
    )
    result = _convert(tool, note, docs)
    assert result.invariant_diff is None
    expected = tool.word_tokens(
        tool.scaffolding_body(
            "Alpha beta.\n"
            "→ [[sase_blog_zettel/x|Dropped Label]]\n"
            "## 1. Gamma\n"
            "Delta %%secret%% epsilon ^bid\n"
        )
    )
    _, body, _, _ = tool.split_frontmatter(result.markdown)
    assert tool.word_tokens(body) == expected


def test_word_token_invariant_detects_divergence(tmp_path: Path) -> None:
    tool = _load_tool()
    expected = ["alpha", "beta"]
    actual = ["alpha", "gamma"]
    diff = tool.first_token_diff(expected, actual)
    assert diff is not None
    assert "token 1" in diff
    assert "beta" in diff
    assert "gamma" in diff


def test_draft_writes_with_content_gates_publish_does_not(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: gated\nsummary: S\n---\n\nTODO later.\n",
    )
    draft = _convert(tool, note, docs, mode="draft")
    assert draft.content
    assert not draft.structural
    tool.persist(draft)
    assert draft.dest_post.is_file()
    publish = _convert(tool, note, docs, mode="publish")
    assert publish.blocks_publish


def test_cli_draft_exits_zero_with_content_blockers(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: T\nslug: cli-draft\nsummary: S\n---\n\nTODO later.\n",
    )
    code = tool.main(
        [
            "--repo",
            str(ROOT),
            "convert",
            str(note),
            "--mode",
            "draft",
            "--docs-dir",
            str(docs),
            "--no-prettier",
            "--date",
            "2026-12-06",
            "--write",
        ]
    )
    assert code == 0
    assert (docs / "blog" / "posts" / "cli-draft.md").is_file()
    code = tool.main(
        [
            "--repo",
            str(ROOT),
            "convert",
            str(note),
            "--mode",
            "publish",
            "--docs-dir",
            str(docs),
            "--no-prettier",
            "--date",
            "2026-12-06",
            "--write",
        ]
    )
    assert code == 1


def test_fixture_note_converts_cleanly(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    result = _convert(tool, FIXTURE_NOTE, docs, prettier=False)
    assert result.structural == [], _issue_text(result.structural)
    assert result.content == [], _issue_text(result.content)
    assert result.invariant_diff is None
    assert '!!! note "Remember"' in result.markdown
    assert '??? tip "Peek"' in result.markdown
    assert "<!-- more -->" in result.markdown
    assert "https://sase.sh/start/" in result.markdown
    assert "[^1]" in result.markdown
    assert "authors:" in result.markdown
    assert "image_width:" in result.markdown
    tool.persist(result)
    assert (docs / "images" / "blog" / "fixture-essay" / "hero.png").is_file()


def test_preview_build_only_leaves_repo_clean(tmp_path: Path) -> None:
    tool = _load_tool()
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "docs", repo / "docs")
    shutil.copy2(ROOT / "mkdocs.yml", repo / "mkdocs.yml")
    before = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = tool.convert_note(
        FIXTURE_NOTE,
        docs_dir=repo / "docs",
        mode="draft",
        repo_root=ROOT,
        publish_date=dt.date(2026, 12, 6),
        prettier=False,
    )
    tool.persist(result)
    after = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert after == before
    assert result.dest_post.is_file()
    assert result.dest_post.is_relative_to(repo)


def test_verify_built_post_accepts_good_page_and_index_link(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(tmp_path)
    assert tool.verify_built_post(site_dir, "example") == []


def test_verify_built_post_rejects_two_h1_elements(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(
        tmp_path,
        post_html=BUILT_POST_HTML.replace("</h1>", "</h1><h1>Second</h1>"),
    )
    errors = tool.verify_built_post(site_dir, "example")
    assert any("exactly one <h1>" in error for error in errors)


def test_verify_built_post_rejects_empty_article_author(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(
        tmp_path,
        post_html=BUILT_POST_HTML.replace(
            'content="https://github.com/bbugyi200"', 'content=" "'
        ),
    )
    errors = tool.verify_built_post(site_dir, "example")
    assert any("empty article:author content" in error for error in errors)


def test_verify_built_post_rejects_missing_article_author(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(
        tmp_path,
        post_html=BUILT_POST_HTML.replace(
            '<meta property="article:author" content="https://github.com/bbugyi200">',
            "",
        ),
    )
    errors = tool.verify_built_post(site_dir, "example")
    assert any("missing article:author" in error for error in errors)


def test_verify_built_post_rejects_missing_image_alt(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(
        tmp_path,
        post_html=BUILT_POST_HTML.replace(
            '<meta property="og:image:alt" content="A useful image description">',
            "",
        ),
    )
    errors = tool.verify_built_post(site_dir, "example")
    assert any("missing non-empty og:image:alt" in error for error in errors)


def test_verify_built_post_rejects_missing_index_link(tmp_path: Path) -> None:
    tool = _load_tool()
    site_dir = _built_site(
        tmp_path,
        index_html="<html><body>No post here</body></html>",
    )
    errors = tool.verify_built_post(site_dir, "example")
    assert any("does not link to posts/example/" in error for error in errors)


def test_title_card_fallback_when_note_has_no_image(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: Card Title\nslug: card-post\nsummary: S\n---\n\nWords here.\n",
    )
    result = _convert(tool, note, docs)
    assert result.structural == []
    assert result.content == []
    assert result.title_card == ("Card Title", None)
    assert "image: images/blog/card-post/card.png" in result.markdown
    assert "image_alt: Card Title" in result.markdown
    assert "image_width: 1200" in result.markdown
    assert "image_height: 630" in result.markdown
    tool.persist(result)
    card = docs / "images" / "blog" / "card-post" / "card.png"
    assert card.is_file()
    with Image.open(card) as image:
        assert image.size == (1200, 630)


def test_title_card_bytes_are_deterministic(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: Same Title\nslug: same-card\nsummary: S\n---\n\nWords.\n",
    )
    first = _convert(tool, note, docs)
    tool.persist(first)
    card = docs / "images" / "blog" / "same-card" / "card.png"
    before = card.read_bytes()
    second = _convert(tool, note, docs)
    tool.persist(second)
    assert card.read_bytes() == before


def test_note_supplied_image_wins_over_title_card(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\n"
        "title: T\n"
        "slug: supplied\n"
        "summary: S\n"
        "image: hero.png\n"
        "image_alt: Hero\n"
        "---\n\n"
        "See ![Hero](hero.png).\n",
    )
    (note.parent / "hero.png").write_bytes(_png_bytes(64, 32))
    result = _convert(tool, note, docs)
    assert result.title_card is None
    assert "image: images/blog/supplied/hero.png" in result.markdown
    tool.persist(result)
    assert not (docs / "images" / "blog" / "supplied" / "card.png").exists()


def test_portable_variant_shape(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    result = _convert(tool, FIXTURE_NOTE, docs, prettier=False)
    portable = tool.portable_markdown(result)
    mapping, body, _, _ = tool.split_frontmatter(portable)
    assert set(mapping) == {"title", "description", "canonical_url"}
    assert mapping["title"] == "Fixture Essay"
    assert mapping["description"] == (
        "A converted fixture post used to exercise the blog configuration."
    )
    assert mapping["canonical_url"] == "https://sase.sh/blog/posts/fixture-essay/"
    assert "<!-- more -->" not in portable
    assert "Generated by tools/blog_import" not in portable
    assert "https://sase.sh/images/blog/fixture-essay/hero.png" in portable
    assert '!!! note "Remember"' not in portable
    assert "> **Remember**" in portable
    assert "<details>" in portable
    assert "<summary>Peek</summary>" in portable
    assert "https://sase.sh/start/" in portable
    assert portable.rstrip().endswith(
        "*Originally published at "
        "[https://sase.sh/blog/posts/fixture-essay/]"
        "(https://sase.sh/blog/posts/fixture-essay/).*"
    )


def test_portable_variant_written_to_dist(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    result = _convert(tool, FIXTURE_NOTE, docs, prettier=False)
    repo = tmp_path / "repo"
    dest = tool.write_portable(result, repo)
    assert dest == repo / "dist" / "blog" / "fixture-essay.portable.md"
    assert dest.is_file()
    assert "canonical_url" in dest.read_text(encoding="utf-8")


def test_portable_variant_with_title_card_fallback(tmp_path: Path) -> None:
    tool = _load_tool()
    docs = _docs(tmp_path)
    note = _vault(
        tmp_path,
        "---\ntitle: No Image Post\nslug: no-image\nsummary: Desc.\n---\n\n"
        "Body with ![Alt](pic.png).\n",
    )
    Image.new("RGB", (8, 4)).save(note.parent / "pic.png")
    result = _convert(tool, note, docs)
    assert result.title_card is not None
    portable = tool.portable_markdown(result)
    assert "https://sase.sh/images/blog/no-image/pic.png" in portable
    assert "<!-- more -->" not in portable
