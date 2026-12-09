"""Tests for the live post checker (``tools/blog_verify_live``).

No test may hit the network: every case runs against saved HTML/XML
fixtures or a local stub HTTP server.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "blog_verify_live"


def _load_tool() -> ModuleType:
    from importlib.machinery import SourceFileLoader

    loader = SourceFileLoader("blog_verify_live_tool", str(TOOL_PATH))
    spec = importlib.util.spec_from_loader("blog_verify_live_tool", loader)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["blog_verify_live_tool"] = module
    spec.loader.exec_module(module)
    return module


def _post_html(
    base: str,
    slug: str,
    *,
    canonical: str | None = None,
    missing_og: tuple[str, ...] = (),
    beacons: int = 1,
) -> bytes:
    canonical = canonical if canonical is not None else f"{base}/blog/posts/{slug}/"
    tags = {
        "og:title": "Fixture Essay",
        "og:description": "A converted fixture post.",
        "og:url": f"{base}/blog/posts/{slug}/",
        "og:image": f"{base}/images/blog/{slug}/card.png",
        "og:image:alt": "Fixture Essay",
    }
    lines = [
        "<html><head>",
        f'<link rel="canonical" href="{canonical}" />',
    ]
    for name, content in tags.items():
        if name in missing_og:
            continue
        lines.append(f'<meta property="{name}" content="{content}" />')
    for _ in range(beacons):
        lines.append(
            '<script defer src="https://static.cloudflareinsights.com/beacon.min.js" '
            '\'data-cf-beacon=\'{"token": ""}\'></script>'
        )
    lines.append("</head><body>Fixture.</body></html>")
    return "\n".join(lines).encode()


def _blog_index(base: str, slug: str, *, listed: bool = True) -> bytes:
    link = f'<a href="/blog/posts/{slug}/">Fixture</a>' if listed else "<p>Empty.</p>"
    return f"<html><body>{link}</body></html>".encode()


def _feed(base: str, slug: str, *, with_post: bool = True) -> bytes:
    item = (
        f"<item><title>Fixture</title><link>{base}/blog/posts/{slug}/</link>"
        f"<guid>{base}/blog/posts/{slug}/</guid></item>"
        if with_post
        else "<item><title>Other</title><link>https://sase.sh/blog/posts/other/</link></item>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0"><channel><title>SASE</title>{item}</channel></rss>'
    ).encode()


_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _StubHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        routes = self.server.routes  # type: ignore[attr-defined]
        recorded_headers = self.server.request_headers  # type: ignore[attr-defined]
        if recorded_headers is not None:
            recorded_headers[self.path] = dict(self.headers.items())
        route = routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"nope")
            return
        status, headers, body = route
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@contextlib.contextmanager
def _serve(
    routes: dict[str, tuple[int, dict[str, str], bytes]],
    request_headers: dict[str, dict[str, str]] | None = None,
):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.routes = routes  # type: ignore[attr-defined]
    server.request_headers = request_headers  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _live_routes(
    base_holder: dict[str, str],
    slug: str,
    *,
    missing_og: tuple[str, ...] = (),
    canonical: str | None = None,
    beacons: int = 1,
    listed: bool = True,
    with_post: bool = True,
    feed_path: str = "/feed_rss_created.xml",
    legacy_target: str = "/blog/",
) -> dict[str, tuple[int, dict[str, str], bytes]]:
    def routes(base: str) -> dict[str, tuple[int, dict[str, str], bytes]]:
        post_path = f"/blog/posts/{slug}/"
        table: dict[str, tuple[int, dict[str, str], bytes]] = {
            post_path: (
                200,
                {"Content-Type": "text/html"},
                _post_html(
                    base,
                    slug,
                    canonical=canonical,
                    missing_og=missing_og,
                    beacons=beacons,
                ),
            ),
            f"/images/blog/{slug}/card.png": (
                200,
                {"Content-Type": "image/png"},
                _PNG,
            ),
            "/blog/": (
                200,
                {"Content-Type": "text/html"},
                _blog_index(base, slug, listed=listed),
            ),
            feed_path: (
                200,
                {"Content-Type": "application/rss+xml"},
                _feed(base, slug, with_post=with_post),
            ),
        }
        for legacy in (
            "/blog/posts/structured-agentic-software-engineering/",
            "/blog/posts/why-coding-agents-need-orchestration/",
            "/series/agentic-software-engineering/",
        ):
            table[legacy] = (
                301,
                {"Location": legacy_target, "Content-Type": "text/html"},
                b"redirect",
            )
        return table

    # Routes embed the base URL, which needs the live port: resolve lazily.
    return _LazyRoutes(routes, base_holder)


class _LazyRoutes(dict):
    def __init__(self, build, holder):  # noqa: ANN001, ANN204
        super().__init__()
        self._build = build
        self._holder = holder

    def get(self, key, default=None):  # noqa: ANN001, ANN204
        table = self._build(self._holder["base"])
        return table.get(key, default)


def _statuses(checks) -> dict[str, str]:  # noqa: ANN001, ANN202
    return {check.name: check.status for check in checks}


def test_all_checks_pass_against_stub() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(_live_routes(holder, slug)) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    assert all(check.status == "pass" for check in checks), [
        check.render() for check in checks
    ]
    names = {check.name for check in checks}
    assert names == {
        "post-200",
        "canonical",
        "og-tags",
        "og-image-200",
        "blog-index",
        "rss-feed",
        "legacy-redirect:/blog/posts/structured-agentic-software-engineering/",
        "legacy-redirect:/blog/posts/why-coding-agents-need-orchestration/",
        "legacy-redirect:/series/agentic-software-engineering/",
        "analytics-beacon",
    }


def test_missing_og_tag_fails_but_beacon_warns_only() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(
        _live_routes(holder, slug, missing_og=("og:image:alt",), beacons=0)
    ) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    by_name = _statuses(checks)
    assert by_name["og-tags"] == "fail"
    assert by_name["analytics-beacon"] == "warn"
    assert by_name["post-200"] == "pass"
    # Warnings never fail the run: only the og-tags failure exits non-zero.
    assert tool.main(["--base-url", base, slug]) == 1


def test_clean_stub_exits_zero() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(_live_routes(holder, slug)) as base:
        holder["base"] = base
        assert tool.main(["--base-url", base, slug]) == 0


def test_duplicate_beacon_warns_only() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(_live_routes(holder, slug, beacons=2)) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
        analytics = next(c for c in checks if c.name == "analytics-beacon")
        assert analytics.status == "warn"
        assert "2" in analytics.detail
        assert all(
            check.status == "pass"
            for check in checks
            if check.name != "analytics-beacon"
        )
        assert tool.main(["--base-url", base, slug]) == 0


def test_post_page_request_accepts_html() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    headers: dict[str, dict[str, str]] = {}
    with _serve(_live_routes(holder, slug), headers) as base:
        holder["base"] = base
        tool.verify_post(slug, base_url=base)
    post_headers = headers[f"/blog/posts/{slug}/"]
    assert "text/html" in post_headers["Accept"]


def test_wrong_canonical_fails() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(
        _live_routes(holder, slug, canonical="https://sase.sh/blog/posts/other/")
    ) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    assert _statuses(checks)["canonical"] == "fail"


def test_legacy_redirect_to_wrong_target_fails() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(
        _live_routes(holder, slug, legacy_target="https://sase.sh/start/")
    ) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    by_name = _statuses(checks)
    assert all(
        value == "fail"
        for name, value in by_name.items()
        if name.startswith("legacy-redirect:")
    )


def test_feed_fallback_path_passes() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    routes = _live_routes(holder, slug, feed_path="/blog/feed_rss_created.xml")
    with _serve(routes) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    assert _statuses(checks)["rss-feed"] == "pass"


def test_feed_without_post_fails() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(_live_routes(holder, slug, with_post=False)) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    assert _statuses(checks)["rss-feed"] == "fail"


def test_blog_index_without_post_fails() -> None:
    tool = _load_tool()
    slug = "fixture-essay"
    holder: dict[str, str] = {}
    with _serve(_live_routes(holder, slug, listed=False)) as base:
        holder["base"] = base
        checks = tool.verify_post(slug, base_url=base)
    assert _statuses(checks)["blog-index"] == "fail"


def test_parse_helpers_read_saved_fixtures() -> None:
    tool = _load_tool()
    page = tool.parse_post_page(
        _post_html("https://sase.sh", "why-i-built-sase").decode("utf-8")
    )
    assert page.canonical == "https://sase.sh/blog/posts/why-i-built-sase/"
    assert page.og["og:image:alt"] == "Fixture Essay"
    assert page.beacons == 1
    assert tool.feed_has_post(
        _feed("https://sase.sh", "why-i-built-sase"),
        "https://sase.sh/blog/posts/why-i-built-sase/",
        "why-i-built-sase",
    )
    assert not tool.feed_has_post(
        _feed("https://sase.sh", "why-i-built-sase", with_post=False),
        "https://sase.sh/blog/posts/why-i-built-sase/",
        "why-i-built-sase",
    )
    # Malformed XML falls back to a substring scan.
    assert tool.feed_has_post(
        b"<rss><channel>https://sase.sh/blog/posts/why-i-built-sase/",
        "https://sase.sh/blog/posts/why-i-built-sase/",
        "why-i-built-sase",
    )


def test_parse_edge_injected_beacon_counts_once() -> None:
    tool = _load_tool()
    page = tool.parse_post_page(
        '<script type="module" '
        'src="https://static.cloudflareinsights.com/beacon.min.js/vce70…" '
        'integrity="sha512-…" data-cf-beacon=\'{"token":"x"}\' '
        'crossorigin="anonymous"></script>'
    )
    assert page.beacons == 1


def test_tool_script_is_executable_and_stdlib_only() -> None:
    assert TOOL_PATH.exists()
    assert TOOL_PATH.stat().st_mode & 0o111
    text = TOOL_PATH.read_text(encoding="utf-8")
    assert "import PIL" not in text
    assert "import yaml" not in text
    assert "import requests" not in text
