"""A repo clone in another workspace never becomes this run's work to commit.

Regression coverage for ``research.bob-cli-13l.plan``: SASE told that run to commit
another live agent's files, then rejected every way of declining.
"""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from sase.linked_repos import opened_repo_records
from sase.llm_provider.commit_finalizer_baseline import load_finalizer_baseline_records
from sase.llm_provider.commit_finalizer_raw_commits import absorb_raw_local_commits
from sase.turns._workspace_retention.discover import discover_workspace_retention_repos
from tests._foreign_workspace_open_support import (
    EXTERNAL_NAME,
    LINKED_NAME,
    ForeignOpenLayout,
    foreign_open_layout,
)
from tests.finalizers_live_e2e_test_helpers import run_git

__all__ = ["foreign_open_layout"]

both_kinds = pytest.mark.parametrize("ref", [LINKED_NAME, EXTERNAL_NAME])


def _baseline_paths(artifacts: Path) -> set[str]:
    return {record.path for record in load_finalizer_baseline_records(artifacts) or ()}


@both_kinds
def test_foreign_dirty_clones_create_no_obligation(
    foreign_open_layout: ForeignOpenLayout, ref: str
) -> None:
    layout = foreign_open_layout
    foreign = [layout.clone(ref, num) for num in (19, 18)]
    for clone in foreign:
        (clone / "README.md").write_text("another agent's edit\n", encoding="utf-8")

    assert layout.open(ref, 19) == 0
    assert layout.open(ref, 18) == 0
    # The other agent keeps working after this run looked at its checkout.
    for clone in foreign:
        (clone / "README.md").write_text("a later edit\n", encoding="utf-8")
        (clone / "new.txt").write_text("a new file\n", encoding="utf-8")

    publication = layout.publish()

    assert publication.context.obligations == []
    assert publication.payload["submission_required"] is False
    assert _baseline_paths(layout.artifacts).isdisjoint(map(str, foreign))


@both_kinds
@pytest.mark.parametrize("own_first", [True, False])
def test_own_clone_stays_an_obligation_beside_a_foreign_open(
    foreign_open_layout: ForeignOpenLayout, ref: str, own_first: bool
) -> None:
    layout = foreign_open_layout
    own = layout.clone(ref, 11)
    (layout.clone(ref, 19) / "README.md").write_text("theirs\n", encoding="utf-8")

    for num in (11, 19) if own_first else (19, 11):
        assert layout.open(ref, num) == 0
    (own / "README.md").write_text("mine\n", encoding="utf-8")

    assert layout.obligated_checkouts() == {str(own)}
    assert str(own) in _baseline_paths(layout.artifacts)
    record = opened_repo_records(layout.artifacts)[ref]
    assert record["workspace_dir"] == str(own)
    assert "baseline_error" not in record


@both_kinds
def test_direct_write_to_a_foreign_clone_is_advised_not_owed(
    foreign_open_layout: ForeignOpenLayout, ref: str
) -> None:
    layout = foreign_open_layout
    assert layout.open(ref, 19) == 0
    stray = layout.clone(ref, 19) / "stray.txt"
    stray.write_text("written by this run\n", encoding="utf-8")
    layout.record_write(stray)

    publication = layout.publish()

    assert publication.context.obligations == []
    [entry] = publication.payload["unscanned_writes"]
    assert entry["path"] == str(stray)
    assert entry["checkout"] == str(layout.clone(ref, 19))
    assert entry["action"] == "open_and_move"
    assert entry["repo_name"] == ref
    assert entry["target"] == ref


def test_direct_write_without_an_inventory_match_asks_to_relocate(
    foreign_open_layout: ForeignOpenLayout,
) -> None:
    from sase.repo_inventory import RepoInventory

    layout = foreign_open_layout
    assert layout.open(LINKED_NAME, 19) == 0
    layout.monkeypatch.setattr(
        "sase.repo_inventory.collect_repo_inventory",
        lambda *_args, **_kwargs: RepoInventory(()),
    )
    stray = layout.linked(19) / "stray.txt"
    stray.write_text("written by this run\n", encoding="utf-8")
    layout.record_write(stray)

    publication = layout.publish()

    assert publication.context.obligations == []
    [entry] = publication.payload["unscanned_writes"]
    assert entry["action"] == "relocate_or_discard"


@both_kinds
def test_raw_commit_in_a_foreign_clone_is_never_absorbed(
    foreign_open_layout: ForeignOpenLayout, ref: str
) -> None:
    layout = foreign_open_layout
    foreign = layout.clone(ref, 19)
    assert layout.open(ref, 19) == 0
    # No agent trailer: a foreign trailer alone would already exempt the commit.
    (foreign / "README.md").write_text("committed elsewhere\n", encoding="utf-8")
    run_git(foreign, "commit", "-qam", "their local commit")
    head = run_git(foreign, "rev-parse", "HEAD").stdout

    absorbed = absorb_raw_local_commits(str(layout.checkout(11)), layout.artifacts)

    assert absorbed == ()
    assert run_git(foreign, "rev-parse", "HEAD").stdout == head
    assert layout.publish().context.obligations == []


@pytest.mark.parametrize("deleted", [False, True])
def test_workspace_retention_ignores_foreign_clones(
    foreign_open_layout: ForeignOpenLayout, deleted: bool
) -> None:
    layout = foreign_open_layout
    foreign = layout.linked(19)
    (foreign / "README.md").write_text("theirs\n", encoding="utf-8")
    for num in (19, 11):
        assert layout.open(LINKED_NAME, num) == 0
    if deleted:
        shutil.rmtree(foreign)

    repos, origin_ids = discover_workspace_retention_repos(
        str(layout.artifacts), str(layout.checkout(11))
    )

    assert {repo.path for repo in repos} == {
        str(layout.checkout(11)),
        str(layout.linked(11)),
    }
    assert set(origin_ids) == {"linked:core", "primary"}
