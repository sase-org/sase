"""Bead pages are seeded inside the bead-store commit that births a bead."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from sase.bead.model import IssueType
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.bead.sync import bead_state_is_clean, commit_epic_graph_checkpoint
from sase.bead_pages.paths import bead_page_path
from sase.bead_pages.seeding import seed_missing_bead_pages
from sase.core.paths import sase_projects_dir
from sase.sdd.store import SddStore

_BEADS_REMOTE = "git@github.com:sase-org/sase--beads.git"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path, remote: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "checkout", "-q", "-B", "main")
    _git(repo, "config", "user.name", "SASE Test")
    _git(repo, "config", "user.email", "sase-test@example.com")
    _git(repo, "remote", "add", "origin", remote)


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _head_files(repo: Path) -> list[str]:
    listing = _git(repo, "show", "--name-only", "--format=", "HEAD").stdout
    return [line for line in listing.splitlines() if line]


@dataclass(frozen=True)
class _Sidecar:
    checkout: Path
    beads: Path
    store: SddStore

    def project(self) -> BeadProject:
        return BeadProject(self.beads, beads_dirname=BEADS_DIRNAME_ROOT)

    def page(self, bead_id: str) -> Path:
        return self.beads / bead_page_path(bead_id)


@pytest.fixture
def sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Sidecar:
    """A registered checkout whose hosted beads sidecar is a real git clone."""

    checkout = tmp_path / "checkout"
    plans = checkout / "sase" / "repos" / "plans"
    beads = checkout / "sase" / "repos" / "beads"
    _init_git_repo(checkout, "git@github.com:sase-org/sase.git")
    _init_git_repo(plans, "git@github.com:sase-org/sase--plans.git")
    _init_git_repo(beads, _BEADS_REMOTE)
    project_dir = sase_projects_dir() / "sase"
    project_dir.mkdir(parents=True)
    (project_dir / "sase.sase").write_text(
        f"WORKSPACE_DIR: {checkout}\n", encoding="utf-8"
    )
    marker = checkout / ".sase" / "checkout.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "project_name": "sase",
                "project_key": "sase",
                "workspace_num": 3,
                "primary_workspace_dir": str(checkout),
                "registry_path": str(checkout / "registry.json"),
            }
        ),
        encoding="utf-8",
    )
    with BeadProject.init(beads, beads_dirname=BEADS_DIRNAME_ROOT):
        pass
    _commit_all(beads, "init beads")
    store = SddStore(
        storage="sidecar_repos",
        sdd_dir=plans,
        repo_root=plans,
        provider="github",
        remote_url="git@github.com:sase-org/sase--plans.git",
        beads_dir=beads,
        beads_remote_url=_BEADS_REMOTE,
    )
    monkeypatch.setattr("sase.sdd.store.resolve_sdd_store", lambda *_a, **_k: store)
    monkeypatch.setattr(
        "sase.bead_pages.associations._build.load_artifact_records",
        lambda _project: (),
    )
    return _Sidecar(checkout, beads, store)


def _create_epic(sidecar: _Sidecar, phases: int = 2) -> tuple[str, list[str]]:
    with sidecar.project() as project:
        epic = project.create("Seeded epic", IssueType.PLAN)
        phase_ids = [
            project.create(f"Phase {index}", IssueType.PHASE, parent_id=epic.id).id
            for index in range(1, phases + 1)
        ]
    return epic.id, phase_ids


def _create_task(sidecar: _Sidecar, title: str = "Filed task") -> str:
    with sidecar.project() as project:
        return project.create(title, IssueType.TASK, task_type="bug", size="small").id


# --- Seeding contract ------------------------------------------------------


def test_seeds_every_missing_page_in_a_touched_lineage(sidecar: _Sidecar) -> None:
    unrelated = _create_task(sidecar, "Already committed")
    _commit_all(sidecar.beads, "commit unrelated bead")
    epic_id, phase_ids = _create_epic(sidecar)

    written = seed_missing_bead_pages(sidecar.beads)

    expected = {sidecar.page(epic_id), *(sidecar.page(pid) for pid in phase_ids)}
    assert set(written) == expected
    assert sidecar.page(epic_id) == sidecar.beads / "pages" / epic_id / "README.md"
    root_page = sidecar.page(epic_id).read_text(encoding="utf-8")
    assert root_page.startswith(f"# Bead: {epic_id} — Seeded epic\n")
    assert not sidecar.page(unrelated).exists()
    # The roster belongs to `sase bead pages refresh`, never to a seed.
    assert not (sidecar.beads / "pages" / "README.md").exists()


def test_a_phase_appended_to_an_existing_epic_stream_is_seeded(
    sidecar: _Sidecar,
) -> None:
    epic_id, _phase_ids = _create_epic(sidecar, phases=1)
    seed_missing_bead_pages(sidecar.beads)
    _commit_all(sidecar.beads, "epic with pages")
    with sidecar.project() as project:
        late = project.create("Late phase", IssueType.PHASE, parent_id=epic_id).id

    written = seed_missing_bead_pages(sidecar.beads)

    assert written == (sidecar.page(late),)


def test_existing_page_bytes_are_never_overwritten(sidecar: _Sidecar) -> None:
    epic_id, phase_ids = _create_epic(sidecar)
    full_page = sidecar.page(epic_id)
    full_page.parent.mkdir(parents=True)
    full_page.write_bytes(b"full page with associations\n")

    written = seed_missing_bead_pages(sidecar.beads)

    assert set(written) == {sidecar.page(pid) for pid in phase_ids}
    assert full_page.read_bytes() == b"full page with associations\n"


def test_all_pages_present_skips_every_store_read(
    sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = _create_task(sidecar)
    assert seed_missing_bead_pages(sidecar.beads) == (sidecar.page(task_id),)
    opened: list[object] = []
    monkeypatch.setattr(
        "sase.bead.store_locator.open_bead_project_for_beads_dir",
        lambda *args: opened.append(args),
    )
    monkeypatch.setattr(
        "sase.sdd.store.resolve_sdd_store",
        lambda *args, **_kwargs: opened.append(args),
    )

    assert seed_missing_bead_pages(sidecar.beads) == ()
    assert opened == []


@pytest.mark.parametrize(
    "store_kwargs",
    [
        {"storage": "sidecar_repos", "beads_dir": None},
        {"storage": "separate_repo"},
    ],
    ids=["sidecar-without-beads-repo", "not-a-sidecar"],
)
def test_stores_without_a_hosted_beads_sidecar_are_a_noop(
    sidecar: _Sidecar,
    monkeypatch: pytest.MonkeyPatch,
    store_kwargs: dict[str, object],
) -> None:
    _create_task(sidecar)
    store = SddStore(
        sdd_dir=sidecar.store.sdd_dir,
        repo_root=sidecar.store.repo_root,
        **store_kwargs,  # type: ignore[arg-type]
    )
    opened: list[object] = []
    monkeypatch.setattr(
        "sase.bead.store_locator.open_bead_project_for_beads_dir",
        lambda *args: opened.append(args),
    )

    assert seed_missing_bead_pages(sidecar.beads, store=store) == ()
    assert opened == []
    assert not (sidecar.beads / "pages").exists()


def test_a_store_nested_inside_another_repository_is_a_noop(tmp_path: Path) -> None:
    repo = tmp_path / "primary"
    _init_git_repo(repo, "git@github.com:sase-org/sase.git")
    beads = repo / "sdd" / "beads"
    with BeadProject.init(repo, beads_dirname="sdd/beads") as project:
        project.create("In-tree bead", IssueType.PLAN)

    assert seed_missing_bead_pages(beads) == ()
    assert not (repo / "pages").exists()


def test_render_errors_are_swallowed_and_leave_no_page(
    sidecar: _Sidecar,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _create_epic(sidecar)

    def explode(*_args: object, **_kwargs: object) -> bytes:
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(
        "sase.bead_pages.rendering.render_bead_page_detail_bytes", explode
    )

    assert seed_missing_bead_pages(sidecar.beads) == ()
    assert "renderer exploded" in caplog.text
    assert not (sidecar.beads / "pages").exists()


def test_a_failed_write_rolls_back_every_page_it_wrote(sidecar: _Sidecar) -> None:
    first = _create_task(sidecar, "First")
    second = _create_task(sidecar, "Second")
    blocked, kept = sorted((first, second), reverse=True)
    # A file where the later lineage's directory belongs makes its write fail
    # after the earlier lineage's page was already written.
    pages = sidecar.beads / "pages"
    pages.mkdir()
    (pages / blocked).write_text("not a directory", encoding="utf-8")

    assert seed_missing_bead_pages(sidecar.beads) == ()
    assert not sidecar.page(kept).exists()
    assert not (pages / kept).exists()


def test_seeding_never_builds_the_association_index(
    sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, _phase_ids = _create_epic(sidecar)

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("seeding must not scan associations")

    monkeypatch.setattr(
        "sase.bead_pages.associations.build_bead_association_index", forbidden
    )
    monkeypatch.setattr(
        "sase.bead_pages.associations._build.build_bead_association_index",
        forbidden,
    )

    written = seed_missing_bead_pages(sidecar.beads)

    assert sidecar.page(epic_id) in written


# --- Commit choke points ---------------------------------------------------


def test_epic_graph_checkpoint_commits_every_lineage_page(sidecar: _Sidecar) -> None:
    epic_id, phase_ids = _create_epic(sidecar)

    assert commit_epic_graph_checkpoint(sidecar.beads, epic_id) is True

    committed = set(_head_files(sidecar.beads))
    assert f"pages/{epic_id}/README.md" in committed
    for phase_id in phase_ids:
        assert f"pages/{epic_id}/{phase_id}.md" in committed
    assert f"events/streams/{epic_id}.jsonl" in committed
    assert bead_state_is_clean(sidecar.beads)


def _cli_mutation(sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route the CLI mutation lane at the sidecar fixture's store."""

    from sase.bead.cli_location import BeadsLocation

    location = BeadsLocation(
        sidecar.beads,
        BEADS_DIRNAME_ROOT,
        storage="sidecar_repos",
        store=sidecar.store,
    )
    monkeypatch.setattr(
        "sase.bead.cli_common.get_project",
        lambda **_kwargs: sidecar.project(),
    )
    monkeypatch.setattr(
        "sase.bead.operation_context.location_from_operation_context",
        lambda *_args, **_kwargs: location,
    )


def test_bead_create_commit_carries_the_new_page(
    sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.cli_common import auto_commit_bead_store, bead_store_mutation

    _cli_mutation(sidecar, monkeypatch)

    with bead_store_mutation(auto_commit_bead_store, no_push=True) as mutation:
        issue = mutation.project.create(
            "Filed task", IssueType.TASK, task_type="bug", size="small"
        )
        mutation.commit(f"chore(beads): create {issue.id}")

    assert f"pages/{issue.id}/README.md" in _head_files(sidecar.beads)
    assert bead_state_is_clean(sidecar.beads)


def test_later_mutations_never_rewrite_an_existing_page(
    sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.cli_common import auto_commit_bead_store, bead_store_mutation

    _cli_mutation(sidecar, monkeypatch)
    task_id = _create_task(sidecar)
    page = sidecar.page(task_id)
    page.parent.mkdir(parents=True)
    page.write_bytes(b"full page\n")
    _commit_all(sidecar.beads, "full page")

    with bead_store_mutation(auto_commit_bead_store, no_push=True) as mutation:
        mutation.project.append_note(task_id, "still working")
        mutation.commit(f"chore(beads): note {task_id}")

    committed = _head_files(sidecar.beads)
    assert f"events/streams/{task_id}.jsonl" in committed
    assert not [path for path in committed if path.startswith("pages/")]
    assert page.read_bytes() == b"full page\n"


def test_tagged_commit_publication_replaces_the_seed_with_the_full_page(
    sidecar: _Sidecar, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from sase.bead_pages.publication import publish_committed_bead_pages

    epic_id, phase_ids = _create_epic(sidecar, phases=1)
    commit_epic_graph_checkpoint(sidecar.beads, epic_id)
    seed = sidecar.page(phase_ids[0]).read_text(encoding="utf-8")
    (sidecar.checkout / "work.txt").write_text("work\n", encoding="utf-8")
    _git(sidecar.checkout, "add", "work.txt")
    _git(
        sidecar.checkout,
        "commit",
        "-q",
        "-m",
        "feat: land the phase",
        "-m",
        f"SASE_BEAD={phase_ids[0]}",
    )

    @contextmanager
    def acquired_lock(*_args: object, **_kwargs: object):
        yield True

    monkeypatch.setattr("sase.sdd._git_contention.store_git_write_lock", acquired_lock)
    monkeypatch.setattr(
        "sase.sdd.files.commit_sdd_store_files", lambda *_args, **_kwargs: False
    )

    outcome = publish_committed_bead_pages(
        f"feat: land the phase\n\nSASE_BEAD={phase_ids[0]}",
        primary_root=sidecar.checkout,
    )

    assert outcome.error is None
    full = sidecar.page(phase_ids[0]).read_text(encoding="utf-8")
    assert "feat: land the phase" not in seed
    assert "feat: land the phase" in full
