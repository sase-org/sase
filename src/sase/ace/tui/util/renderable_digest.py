"""Stable content digests for Rich renderable trees.

Idle TUI refreshes rebuild prompt-panel documents as new Group/Text objects
with the same visible content. Hashing the tree by content (not identity)
lets render caches survive those rebuilds.
"""

from __future__ import annotations

from hashlib import blake2b
from typing import Any

from rich.console import Group
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from .lazy_syntax import CachedRenderable

#: Optional small, immutable attribute of a ``plain``/``spans`` renderable. It
#: names the state that changes its layout but not its text, such as a fold
#: level, so a change there repaints even when the source text is identical.
LAYOUT_TOKEN_ATTR = "sase_layout_token"


def renderable_content_digest(node: object) -> str:
    """Return a content hash for ``node`` that ignores object identity."""
    hasher = blake2b(digest_size=16)
    _update_digest(hasher, node)
    return hasher.hexdigest()


def _update_digest(hasher: Any, node: object) -> None:
    if isinstance(node, CachedRenderable):
        hasher.update(b"C")
        hasher.update(node.content_digest.encode("ascii"))
        return
    if isinstance(node, Syntax):
        hasher.update(b"S")
        hasher.update(node.code.encode("utf-8", errors="replace"))
        lexer = getattr(node, "lexer", None)
        hasher.update(repr(lexer).encode("utf-8", errors="replace"))
        theme = getattr(node, "theme", "")
        hasher.update(str(theme).encode("utf-8", errors="replace"))
        return
    if isinstance(node, Text):
        _update_text_digest(hasher, node)
        return
    if isinstance(node, Group):
        hasher.update(b"G")
        for child in node.renderables:
            _update_digest(hasher, child)
        return
    if bool(getattr(node, "__sase_card_part__", False)):
        hasher.update(b"K")
        hasher.update(
            str(getattr(node, "card_id", "")).encode("utf-8", errors="replace")
        )
        hasher.update(b"\x00")
        hasher.update(str(getattr(node, "title", "")).encode("utf-8", errors="replace"))
        hasher.update(b"\x00")
        for child in getattr(node, "renderables", ()):
            _update_digest(hasher, child)
        return
    if bool(getattr(node, "__sase_card_block__", False)):
        hasher.update(b"B")
        hasher.update(
            str(getattr(node, "block_id", "")).encode("utf-8", errors="replace")
        )
        hasher.update(b"\x00")
        hasher.update(str(getattr(node, "title", "")).encode("utf-8", errors="replace"))
        hasher.update(b"\x00")
        meta = getattr(node, "meta", None)
        for field in ("number", "label", "glyph", "accent", "status_bucket", "kind"):
            hasher.update(
                str(getattr(meta, field, "")).encode("utf-8", errors="replace")
            )
            hasher.update(b"\x00")
        for child in getattr(node, "renderables", ()):
            _update_digest(hasher, child)
        return
    if bool(getattr(node, "__sase_block_spread_only__", False)):
        hasher.update(b"O")
        for child in getattr(node, "renderables", ()):
            _update_digest(hasher, child)
        return
    if isinstance(node, str):
        hasher.update(b"s")
        hasher.update(node.encode("utf-8", errors="replace"))
        return
    if isinstance(node, bytes):
        hasher.update(b"b")
        hasher.update(node)
        return

    plain = getattr(node, "plain", None)
    spans = getattr(node, "spans", None)
    if isinstance(plain, str):
        hasher.update(b"H")
        hasher.update(plain.encode("utf-8", errors="replace"))
        hasher.update(str(getattr(node, "end", "")).encode("utf-8", errors="replace"))
        layout = getattr(node, LAYOUT_TOKEN_ATTR, None)
        if layout is not None:
            hasher.update(b"L")
            hasher.update(repr(layout).encode("utf-8", errors="replace"))
        if spans:
            for span in spans:
                hasher.update(
                    f"{span.start}:{span.end}:{_style_digest_token(span.style)}".encode(
                        "utf-8", errors="replace"
                    )
                )
        sections = getattr(node, "_sections", None)
        if sections:
            for start, end, section in sections:
                hasher.update(
                    f"{start}:{end}:{type(section).__name__}".encode(
                        "utf-8", errors="replace"
                    )
                )
                logical = getattr(section, "logical_text", None)
                if logical is not None:
                    _update_digest(hasher, logical)
        return

    markup = getattr(node, "markup", None)
    if isinstance(markup, str):
        hasher.update(b"M")
        hasher.update(markup.encode("utf-8", errors="replace"))
        return

    hasher.update(type(node).__name__.encode("utf-8", errors="replace"))
    hasher.update(repr(node).encode("utf-8", errors="replace")[:2048])


def _update_text_digest(hasher: Any, node: Text) -> None:
    hasher.update(b"T")
    hasher.update(node.plain.encode("utf-8", errors="replace"))
    hasher.update(str(node.end).encode("utf-8", errors="replace"))
    for span in node.spans:
        hasher.update(
            f"{span.start}:{span.end}:{_style_digest_token(span.style)}".encode(
                "utf-8", errors="replace"
            )
        )


def _style_digest_token(style: object) -> str:
    if not isinstance(style, Style):
        return str(style)
    token = str(style)
    if not style.meta:
        return token
    meta = ",".join(f"{key}={style.meta[key]!r}" for key in sorted(style.meta))
    return f"{token}|meta:{meta}"


def renderable_cheap_token(node: object) -> object:
    """Return a cheap exact identity/content token for ``node``.

    The token captures the same content facts as
    :func:`renderable_content_digest` but without hashing: ``CachedRenderable``
    children contribute their precomputed ``content_digest`` instead of
    re-hashing their contents, so an unchanged rebuilt document compares
    equal through tuple equality. Callers compare tokens first and only run
    the full digest walk when the token changed.
    """
    if isinstance(node, CachedRenderable):
        return ("C", node.content_digest)
    if isinstance(node, Syntax):
        lexer = getattr(node, "lexer", None)
        theme = getattr(node, "theme", "")
        return ("S", node.code, repr(lexer), str(theme))
    if isinstance(node, Text):
        return (
            "T",
            node.plain,
            str(node.end),
            tuple(
                (span.start, span.end, _style_digest_token(span.style))
                for span in node.spans
            ),
        )
    if isinstance(node, Group):
        return ("G", tuple(renderable_cheap_token(child) for child in node.renderables))
    if bool(getattr(node, "__sase_card_part__", False)):
        return (
            "K",
            str(getattr(node, "card_id", "")),
            str(getattr(node, "title", "")),
            tuple(
                renderable_cheap_token(child)
                for child in getattr(node, "renderables", ())
            ),
        )
    if bool(getattr(node, "__sase_block_spread_only__", False)):
        return (
            "O",
            tuple(
                renderable_cheap_token(child)
                for child in getattr(node, "renderables", ())
            ),
        )
    if bool(getattr(node, "__sase_card_block__", False)):
        meta = getattr(node, "meta", None)
        return (
            "B",
            str(getattr(node, "block_id", "")),
            str(getattr(node, "title", "")),
            tuple(
                str(getattr(meta, field, "")) if meta is not None else ""
                for field in (
                    "number",
                    "label",
                    "glyph",
                    "accent",
                    "status_bucket",
                    "kind",
                )
            ),
            tuple(
                renderable_cheap_token(child)
                for child in getattr(node, "renderables", ())
            ),
        )
    if isinstance(node, str):
        return ("s", node)
    if isinstance(node, bytes):
        return ("b", bytes(node))
    plain = getattr(node, "plain", None)
    if isinstance(plain, str):
        spans = getattr(node, "spans", None)
        span_token: object = None
        try:
            span_token = (
                tuple(
                    (span.start, span.end, _style_digest_token(span.style))
                    for span in spans
                )
                if spans
                else ()
            )
        except Exception:
            span_token = repr(spans)[:512]
        sections = getattr(node, "_sections", None)
        section_token: object = ()
        try:
            if sections:
                section_token = tuple(
                    (
                        start,
                        end,
                        type(section).__name__,
                        renderable_cheap_token(getattr(section, "logical_text", "")),
                    )
                    for start, end, section in sections
                )
        except Exception:
            section_token = repr(sections)[:512]
        return (
            "H",
            plain,
            str(getattr(node, "end", "")),
            getattr(node, LAYOUT_TOKEN_ATTR, None),
            span_token,
            section_token,
        )
    markup = getattr(node, "markup", None)
    if isinstance(markup, str):
        return ("M", markup)
    try:
        return ("R", type(node).__name__, repr(node)[:2048])
    except Exception:
        return ("R", type(node).__name__, "")


__all__ = ["LAYOUT_TOKEN_ATTR", "renderable_cheap_token", "renderable_content_digest"]
