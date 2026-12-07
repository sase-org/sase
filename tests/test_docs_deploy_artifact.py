"""Tests for the deploy-artifact check that derives posts from frontmatter."""

from __future__ import annotations

import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "check_docs_deploy_artifact"


def _load_checker() -> ModuleType:
    name = "check_docs_deploy_artifact_test"
    loader = SourceFileLoader(name, str(TOOL_PATH))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def _write_post(posts_dir: Path, name: str, body: str) -> Path:
    path = posts_dir / name
    path.write_text(body, encoding="utf-8")
    return path


def _write_site(site_dir: Path) -> Path:
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "index.html").write_text(
        '<html><head><meta content="https://sase.sh/images/sase_social_card.png">'
        '</head><body><a href="blog/">Blog</a></body></html>',
        encoding="utf-8",
    )
    (site_dir / "_headers").write_text("/blog/ 301\n", encoding="utf-8")
    (site_dir / "images").mkdir(parents=True)
    (site_dir / "images" / "sase_social_card.png").write_bytes(b"\x89PNG")
    (site_dir / "blog").mkdir(parents=True)
    (site_dir / "blog" / "index.html").write_text("<html></html>", encoding="utf-8")
    (site_dir / "downloads").mkdir(parents=True)
    (site_dir / "downloads" / "sase-handbook.pdf").write_bytes(b"%PDF-1.7")
    return site_dir


def test_zero_posts_passes_without_posts_directory(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")

    assert tool.check_deploy_artifact(site_dir, posts_dir) == []


def test_draft_posts_are_not_expected(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    _write_post(
        posts_dir,
        "draft-essay.md",
        "---\ntitle: Draft\ndraft: true\nslug: draft-essay\n---\n\nBody.\n",
    )

    assert tool.expected_posts(posts_dir) == {}


def test_slug_falls_back_to_file_stem(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    _write_post(posts_dir, "stem-essay.md", "---\ntitle: Stem\n---\n\nBody.\n")

    assert tool.expected_posts(posts_dir) == {"stem-essay": "stem-essay.md"}


def test_one_post_requires_its_built_page(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    _write_post(
        posts_dir,
        "fresh-essay.md",
        "---\ntitle: Fresh\nslug: fresh-essay\n---\n\nBody.\n",
    )
    site_dir = _write_site(tmp_path / "site")

    errors = tool.check_deploy_artifact(site_dir, posts_dir)
    assert any("fresh-essay" in error for error in errors)

    page = site_dir / "blog" / "posts" / "fresh-essay"
    page.mkdir(parents=True)
    (page / "index.html").write_text("<html></html>", encoding="utf-8")

    assert tool.check_deploy_artifact(site_dir, posts_dir) == []


def test_stray_built_directory_fails(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    stray = site_dir / "blog" / "posts" / "stray-essay"
    stray.mkdir(parents=True)
    (stray / "index.html").write_text("<html></html>", encoding="utf-8")

    errors = tool.check_deploy_artifact(site_dir, posts_dir)

    assert any("stray-essay" in error for error in errors)


def test_deleted_draft_slug_leak_fails(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    slug = tool.DELETED_DRAFT_SLUGS[1]
    (site_dir / "blog" / "index.html").write_text(
        f'<html><a href="/blog/posts/{slug}/">old</a></html>', encoding="utf-8"
    )

    errors = tool.check_deploy_artifact(site_dir, posts_dir)

    assert any("leaks" in error and slug in error for error in errors)


def test_hosting_redirects_may_name_retired_slugs(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    slug = tool.DELETED_DRAFT_SLUGS[0]
    (site_dir / "_redirects").write_text(
        f"/blog/posts/{slug}/ /blog/ 301\n", encoding="utf-8"
    )

    assert tool.check_deploy_artifact(site_dir, posts_dir) == []


def test_retired_path_fails(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    retired = site_dir / tool.RETIRED_PATHS[3]
    retired.mkdir(parents=True)

    errors = tool.check_deploy_artifact(site_dir, posts_dir)

    assert any("retired" in error for error in errors)


def test_missing_homepage_blog_link_fails(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    (site_dir / "index.html").write_text("<html><body>No links.</body></html>")

    errors = tool.check_deploy_artifact(site_dir, posts_dir)

    assert any("blog link" in error for error in errors)


def test_non_pdf_handbook_fails(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    (site_dir / "downloads" / "sase-handbook.pdf").write_bytes(b"not a pdf")

    errors = tool.check_deploy_artifact(site_dir, posts_dir)

    assert any("not a PDF" in error for error in errors)


def test_skip_pdf_allows_missing_handbook(tmp_path: Path) -> None:
    tool = _load_checker()
    posts_dir = tmp_path / "posts"
    posts_dir.mkdir()
    site_dir = _write_site(tmp_path / "site")
    (site_dir / "downloads" / "sase-handbook.pdf").unlink()

    assert tool.check_deploy_artifact(site_dir, posts_dir, skip_pdf=True) == []
    errors = tool.check_deploy_artifact(site_dir, posts_dir)
    assert any("sase-handbook.pdf" in error for error in errors)
