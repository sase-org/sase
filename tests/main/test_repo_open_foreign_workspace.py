"""CLI behavior when an open selects another workspace's checkout."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase._linked_repo_markers import OPENED_LINKED_FILENAME, OPENED_SIBLINGS_FILENAME
from sase._observed_repo_markers import OBSERVED_REPOS_FILENAME, observed_repo_records
from sase.linked_repos import opened_repo_records
from sase.llm_provider.commit_finalizer_baseline import FINALIZER_BASELINE_FILENAME
from sase.main._repo_open_markers import record_opened_checkout
from sase.repo_open_log import read_repo_open_events
from sase.workspace_provider.store import WorkspaceStore
from tests._foreign_workspace_open_support import (
    EXTERNAL_NAME,
    LINKED_NAME,
    ForeignOpenLayout,
    foreign_open_layout,
)

__all__ = ["foreign_open_layout"]

_MARKER_FILENAMES = (
    OPENED_LINKED_FILENAME,
    OPENED_SIBLINGS_FILENAME,
    OBSERVED_REPOS_FILENAME,
    FINALIZER_BASELINE_FILENAME,
)


@pytest.mark.parametrize("ref", [LINKED_NAME, EXTERNAL_NAME])
def test_foreign_open_notes_both_workspaces_on_stderr(
    foreign_open_layout: ForeignOpenLayout,
    capsys: pytest.CaptureFixture[str],
    ref: str,
) -> None:
    layout = foreign_open_layout

    assert layout.open(ref, 19) == 0

    output = capsys.readouterr()
    assert output.out == f"{layout.clone(ref, 19)}\n"
    assert "belongs to workspace #19, not workspace #11" in output.err
    assert "edits there are not committed for this run" in output.err
    assert f'`sase repo open {ref} -r "<reason>"` from ' in output.err
    assert str(layout.checkout(11)) in output.err

    record = observed_repo_records(layout.artifacts)[str(layout.clone(ref, 19))]
    assert (record.name, record.workspace_num, record.run_workspace_num) == (
        ref,
        19,
        11,
    )
    assert record.reason == "study the capture code"
    assert record.opened_at
    assert opened_repo_records(layout.artifacts) == {}
    assert not (layout.artifacts / OPENED_LINKED_FILENAME).exists()
    assert not (layout.artifacts / FINALIZER_BASELINE_FILENAME).exists()
    [event] = read_repo_open_events(project="demo")
    assert (event.repo, event.workspace_num) == (ref, 19)


@pytest.mark.parametrize("ref", [LINKED_NAME, EXTERNAL_NAME])
def test_own_workspace_open_prints_no_observation_note(
    foreign_open_layout: ForeignOpenLayout,
    capsys: pytest.CaptureFixture[str],
    ref: str,
) -> None:
    layout = foreign_open_layout

    assert layout.open(ref) == 0

    output = capsys.readouterr()
    assert output.out == f"{layout.clone(ref, 11)}\n"
    assert "belongs to" not in output.err
    assert observed_repo_records(layout.artifacts) == {}
    assert set(opened_repo_records(layout.artifacts)) == {ref}
    [event] = read_repo_open_events(project="demo")
    assert (event.repo, event.workspace_num) == (ref, 11)


def test_primary_checkout_is_named_as_such(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = foreign_open_layout

    assert layout.open(LINKED_NAME, 0) == 0

    assert "belongs to the primary checkout, not workspace #11" in (
        capsys.readouterr().err
    )
    assert set(observed_repo_records(layout.artifacts)) == {str(layout.linked(0))}


def test_legacy_open_classifies_a_sibling_with_its_own_project_file(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = foreign_open_layout

    assert layout.legacy_open(19) == 0
    foreign = capsys.readouterr()
    assert layout.legacy_open(11) == 0
    own = capsys.readouterr()

    assert foreign.out == f"{layout.linked(19)}\n"
    assert "belongs to workspace #19, not workspace #11" in foreign.err
    assert own.out == f"{layout.linked(11)}\n"
    assert "belongs to" not in own.err
    assert set(observed_repo_records(layout.artifacts)) == {str(layout.linked(19))}
    record = opened_repo_records(layout.artifacts)[LINKED_NAME]
    assert record["workspace_dir"] == str(layout.linked(11))
    events = read_repo_open_events(project="demo")
    assert sorted(event.workspace_num for event in events) == [11, 19]


def test_open_of_the_primary_repo_stays_unrecorded(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = foreign_open_layout

    assert layout.open("demo", 19) == 0

    output = capsys.readouterr()
    assert output.out == f"{layout.checkout(19)}\n"
    assert "belongs to" not in output.err
    assert not any((layout.artifacts / name).exists() for name in _MARKER_FILENAMES)


def test_detached_command_writes_no_markers_from_workspace_hints(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    """Monitor and gate commands keep workspace hints but no artifact root."""
    layout = foreign_open_layout
    layout.monkeypatch.delenv("SASE_ARTIFACTS_DIR")

    assert layout.open(LINKED_NAME, 19) == 0
    assert layout.open(LINKED_NAME, 11) == 0

    assert "belongs to" not in capsys.readouterr().err
    assert not any(
        path.name in _MARKER_FILENAMES for path in layout.root.rglob("*.json")
    )


def _record_from_other_project(
    layout: ForeignOpenLayout, *, name: str, kind: str
) -> None:
    other = layout.root / "other"
    spec = layout.root / "sase-home/projects/gh_acme__other/gh_acme__other.sase"
    spec.parent.mkdir(parents=True)
    spec.write_text(
        f"WORKSPACE_DIR: {other}\nPROJECT_NAME: pretty-other\n", encoding="utf-8"
    )
    ctx = replace(
        layout.host_ctx,
        project_name=name if kind == "linked" else "gh_acme__other",
        project_file=str(spec),
        primary_workspace_dir=str(other),
        store=WorkspaceStore(str(other)),
        is_sibling=kind == "linked",
        linked_host_primary_workspace_dir=str(other) if kind == "linked" else None,
    )
    record_opened_checkout(
        ctx,
        name=name,
        kind=kind,  # type: ignore[arg-type]
        path=str(layout.root / "other_11" / "clone"),
        workspace_num=11,
        reason="compare",
    )


def test_other_project_note_uses_display_names_and_omits_a_bare_ref(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    _record_from_other_project(foreign_open_layout, name=LINKED_NAME, kind="linked")

    note = capsys.readouterr().err
    assert (
        "belongs to workspace #11 of project 'pretty-other', "
        "not workspace #11 of this run's project 'demo'"
    ) in note
    assert "gh_acme__other" not in note
    # The bare name can be configured differently in the run's own project.
    assert "sase repo open" not in note


def test_other_project_note_suggests_a_portable_provider_ref(
    foreign_open_layout: ForeignOpenLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    _record_from_other_project(foreign_open_layout, name=EXTERNAL_NAME, kind="external")

    assert f"sase repo open {EXTERNAL_NAME} " in capsys.readouterr().err


@pytest.mark.parametrize(("workspace_num", "observed"), [(11, False), (19, True)])
def test_linked_redirect_hint_agrees_with_the_observation_note(
    foreign_open_layout: ForeignOpenLayout,
    capsys: pytest.CaptureFixture[str],
    workspace_num: int,
    observed: bool,
) -> None:
    from sase.main import repo_handler
    from sase.main.repo_handler_common import RepoMatchResolution

    layout = foreign_open_layout
    real_match = repo_handler._resolve_repo_record

    def redirected(name: str, **kwargs: object) -> RepoMatchResolution:
        resolution = real_match(LINKED_NAME, **kwargs)  # type: ignore[arg-type]
        return replace(resolution, requested=name, match_reason="remote_identity")

    layout.monkeypatch.setattr(repo_handler, "_resolve_repo_record", redirected)

    assert layout.open("gh:acme/core", workspace_num) == 0

    err = capsys.readouterr().err
    assert "matches linked repo 'core'" in err
    assert ("edits and repo tracking use" in err) is not observed
    assert ("Next time, use" in err) is not observed
    assert ("belongs to workspace #19" in err) is observed


def test_foreign_path_is_absent_from_every_owned_marker(
    foreign_open_layout: ForeignOpenLayout,
) -> None:
    layout = foreign_open_layout
    for num in (19, 11, 18):
        assert layout.open(LINKED_NAME, num) == 0

    for name in (OPENED_LINKED_FILENAME, OPENED_SIBLINGS_FILENAME):
        content = Path(layout.artifacts / name).read_text(encoding="utf-8")
        assert str(layout.linked(11)) in content
        assert "demo_19" not in content
        assert "demo_18" not in content
