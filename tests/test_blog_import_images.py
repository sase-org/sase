"""Image and portable-output tests for ``tools/blog_import``."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from PIL import Image

from tests._blog_import_helpers import (
    FIXTURE_NOTE,
    convert,
    make_docs,
    issue_text,
    load_tool,
    vault,
)


def png_bytes(width: int = 8, height: int = 4) -> bytes:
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


def test_local_image_is_copied_and_png_dimensions_set(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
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
    (note.parent / "hero.png").write_bytes(png_bytes(64, 32))
    result = convert(tool, note, docs)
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
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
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
    result = convert(tool, note, docs)
    assert result.structural == []
    assert "image: images/blog/svg-card/icon.svg" in result.markdown
    assert "image_width" not in result.markdown
    assert "image_height" not in result.markdown


def test_missing_image_and_empty_alt_and_remote_image(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: T\nslug: t\nsummary: S\n---\n\n"
        "![](missing.png)\n"
        "![ok](https://example.com/x.png)\n",
    )
    result = convert(tool, note, docs)
    text = issue_text(result.structural)
    assert "empty alt" in text
    assert "missing image" in text
    assert "remote image" in text


def test_title_card_fallback_when_note_has_no_image(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: Card Title\nslug: card-post\nsummary: S\n---\n\nWords here.\n",
    )
    result = convert(tool, note, docs)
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
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: Same Title\nslug: same-card\nsummary: S\n---\n\nWords.\n",
    )
    first = convert(tool, note, docs)
    tool.persist(first)
    card = docs / "images" / "blog" / "same-card" / "card.png"
    before = card.read_bytes()
    second = convert(tool, note, docs)
    tool.persist(second)
    assert card.read_bytes() == before


def test_note_supplied_image_wins_over_title_card(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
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
    (note.parent / "hero.png").write_bytes(png_bytes(64, 32))
    result = convert(tool, note, docs)
    assert result.title_card is None
    assert "image: images/blog/supplied/hero.png" in result.markdown
    tool.persist(result)
    assert not (docs / "images" / "blog" / "supplied" / "card.png").exists()


def test_portable_variant_shape(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    result = convert(tool, FIXTURE_NOTE, docs, prettier=False)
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
    tool = load_tool()
    docs = make_docs(tmp_path)
    result = convert(tool, FIXTURE_NOTE, docs, prettier=False)
    repo = tmp_path / "repo"
    dest = tool.write_portable(result, repo)
    assert dest == repo / "dist" / "blog" / "fixture-essay.portable.md"
    assert dest.is_file()
    assert "canonical_url" in dest.read_text(encoding="utf-8")


def test_portable_variant_with_title_card_fallback(tmp_path: Path) -> None:
    tool = load_tool()
    docs = make_docs(tmp_path)
    note = vault(
        tmp_path,
        "---\ntitle: No Image Post\nslug: no-image\nsummary: Desc.\n---\n\n"
        "Body with ![Alt](pic.png).\n",
    )
    Image.new("RGB", (8, 4)).save(note.parent / "pic.png")
    result = convert(tool, note, docs)
    assert result.title_card is not None
    portable = tool.portable_markdown(result)
    assert "https://sase.sh/images/blog/no-image/pic.png" in portable
    assert "<!-- more -->" not in portable
