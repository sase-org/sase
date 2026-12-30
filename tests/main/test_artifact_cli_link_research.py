"""``sase artifact link add`` checks a report before a bead may name it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.artifact_cli import link_ops
from sase.artifact_cli.link_ops import add_artifact_link
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.linked_repos import sidecar_repo_clone_dir
from sase.sdd.store import write_sdd_store_record
from tests._conftest_environment import redirect_sase_home
from tests.main.test_artifact_project_query import _ATLAS, _REF, _project, _report

_GONE = "research:202608/gone.md"


@pytest.fixture
def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Rows that passed the check, in a project with a report on its remote."""
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    primary = _project(tmp_path, "atlas", _ATLAS)
    (tmp_path / "beads.git").mkdir()
    write_sdd_store_record(
        primary,
        {
            "schema_version": 3,
            "storage": "sidecar_repos",
            "provider": "github",
            "sidecars": {
                role: {"repo": f"example/atlas--{role}", "remote_url": str(remote)}
                for role, remote in {
                    "plans": tmp_path / "atlas.git",
                    "beads": tmp_path / "beads.git",
                    "research": tmp_path / "atlas.git",
                }.items()
            },
        },
    )
    monkeypatch.chdir(primary)
    rows: list[Any] = []
    monkeypatch.setattr(link_ops, "_publication_store", lambda store: store)
    monkeypatch.setattr(
        link_ops,
        "_add_artifact_link_event",
        lambda _store, row: rows.append(row) or {"kind": "added", "row": row},
    )
    _probe("public", "public")
    yield rows
    set_remote_visibility_prober(None)


def _probe(beads: str, research: str) -> None:
    set_remote_visibility_prober(
        lambda url: beads if url.endswith("beads.git") else research
    )


def _add(target: str = _REF, relation: str = "derives-from") -> None:
    add_artifact_link(
        source_ref="bead:atlas-1",
        relation=relation,
        target_ref=target,
        why="Sets the rules",
    )


def test_published_report_is_linked(written: list[Any]) -> None:
    _add()
    assert [row["target_ref"] for row in written] == [_REF]


def test_uncommitted_report_in_the_open_checkout_is_linked(
    written: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fetch(*_args: object, **_kwargs: object) -> None:
        pytest.fail("looked past the open checkout")

    monkeypatch.setattr(
        "sase.artifact_cli.project_query.ensure_hidden_sidecar_clone_root", fetch
    )
    _report(Path(sidecar_repo_clone_dir(Path.cwd(), "research")), "draft")
    _add()
    assert len(written) == 1


def test_missing_report_is_refused(written: list[Any]) -> None:
    with pytest.raises(ValueError, match="does not exist in this project"):
        _add(_GONE)
    assert written == []


def test_unreachable_report_is_refused(written: list[Any], tmp_path: Path) -> None:
    (tmp_path / "atlas.git").rename(tmp_path / "offline.git")
    with pytest.raises(ValueError, match="could not check that"):
        _add()
    assert written == []


@pytest.mark.parametrize(
    ("beads", "research", "problem"),
    [
        ("public", "private", "is private"),
        ("public", "unknown", "could not verify"),
        ("unknown", "private", "could not verify"),
        ("unknown", "unknown", "could not verify"),
        ("unknown", "public", None),
        ("private", "private", None),
        ("private", "unknown", None),
    ],
)
def test_visibility(
    written: list[Any], beads: str, research: str, problem: str | None
) -> None:
    _probe(beads, research)
    if problem is None:
        _add()
        assert len(written) == 1
        return
    with pytest.raises(ValueError, match=problem) as error:
        _add()
    assert "report.md" not in str(error.value)
    assert written == []


def test_other_links_are_not_checked(written: list[Any]) -> None:
    _probe("public", "private")
    _add(_GONE, relation="related")
    _add("plan:202608/gone.md")
    assert len(written) == 2
