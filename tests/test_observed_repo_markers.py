"""Ownership of opened checkouts and the markers for observed ones."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase._observed_repo_markers import (
    OBSERVED_REPOS_FILENAME,
    ObservedRepoRecord,
    OpenedCheckout,
    classify_observed_open,
    observed_repo_records,
    record_observed_repo,
)
from tests._foreign_workspace_open_support import write_checkout_marker


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Bind a run to workspace 11 of ``demo`` and return its artifact root."""
    for name in ("demo", "other"):
        spec = tmp_path / "projects" / name / f"{name}.sase"
        spec.parent.mkdir(parents=True)
        spec.write_text(f"WORKSPACE_DIR: {tmp_path / name}\n", encoding="utf-8")
        (tmp_path / name).mkdir()
        for num in (11, 19):
            write_checkout_marker(
                tmp_path / f"{name}_{num}",
                primary=tmp_path / name,
                workspace_num=num,
            )
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    for key in ("CODEX_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "SASE_GIT_WORKSPACE_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("SASE_GIT_WORKSPACE_NUM", raising=False)
    monkeypatch.setenv(
        "SASE_AGENT_PROJECT_FILE", str(tmp_path / "projects/demo/demo.sase")
    )
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", "11")
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path / "demo_11"))
    return artifacts


def _opened(
    root: Path,
    workspace_num: int,
    *,
    path: str | None = None,
    project: str = "demo",
    spec: str | None = None,
    host_known: bool = True,
    machine_scoped: bool = False,
) -> OpenedCheckout:
    suffix = "" if workspace_num <= 1 else f"_{workspace_num}"
    default = root / f"{project}{suffix}" / "sase/repos/linked/core"
    return OpenedCheckout(
        path=str(root / path if path else default),
        workspace_num=workspace_num,
        host_project_file=str(
            root / f"projects/{spec or project}/{spec or project}.sase"
        ),
        host_primary_dir=str(root / project) if host_known else None,
        machine_scoped=machine_scoped,
    )


def test_own_workspace_number_is_owned(tmp_path: Path, run: Path) -> None:
    assert classify_observed_open(_opened(tmp_path, 11), run) is None


def test_other_workspace_is_observed(tmp_path: Path, run: Path) -> None:
    observed = classify_observed_open(_opened(tmp_path, 19), run)

    assert observed is not None
    assert observed.run_workspace_num == 11
    assert observed.run_checkout_dir == str(tmp_path / "demo_11")
    assert observed.same_project is True


@pytest.mark.parametrize("workspace_num", [0, 1])
def test_primary_checkout_is_observed_from_a_numbered_workspace(
    tmp_path: Path, run: Path, workspace_num: int
) -> None:
    assert classify_observed_open(_opened(tmp_path, workspace_num), run) is not None


@pytest.mark.parametrize("run_num", ["0", "1"])
@pytest.mark.parametrize("opened_num", [0, 1])
def test_zero_and_one_both_name_the_primary_checkout(
    tmp_path: Path,
    run: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_num: str,
    opened_num: int,
) -> None:
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", run_num)
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path / "demo"))
    opened = _opened(tmp_path, opened_num, path="core-primary")

    assert classify_observed_open(opened, run) is None


def test_same_number_in_another_project_is_observed(tmp_path: Path, run: Path) -> None:
    observed = classify_observed_open(_opened(tmp_path, 11, project="other"), run)

    assert observed is not None
    assert observed.same_project is False


def test_path_inside_the_run_checkout_is_owned_whatever_the_selector(
    tmp_path: Path, run: Path
) -> None:
    opened = _opened(
        tmp_path, 19, path="demo_11/sase/repos/linked/core", project="other"
    )

    assert classify_observed_open(opened, run) is None


@pytest.mark.parametrize("workspace_num", [0, 11, 19])
def test_machine_scoped_sidecar_is_owned_for_every_selector(
    tmp_path: Path, run: Path, workspace_num: int
) -> None:
    opened = _opened(
        tmp_path, workspace_num, path="state/repos/agents", machine_scoped=True
    )

    assert classify_observed_open(opened, run) is None


def test_another_projects_machine_scoped_sidecar_is_observed(
    tmp_path: Path, run: Path
) -> None:
    opened = _opened(
        tmp_path,
        11,
        path="state/repos/agents",
        project="other",
        machine_scoped=True,
    )

    assert classify_observed_open(opened, run) is not None


def test_linked_repos_own_project_spec_does_not_change_the_host(
    tmp_path: Path, run: Path
) -> None:
    own = _opened(tmp_path, 11, path="core_11", spec="core")
    foreign = _opened(tmp_path, 11, path="core_11", spec="core", project="other")

    assert classify_observed_open(own, run) is None
    assert classify_observed_open(foreign, run) is not None


@pytest.mark.parametrize(("workspace_num", "owned"), [(11, True), (19, False)])
def test_unknown_host_project_compares_numbers_only(
    tmp_path: Path, run: Path, workspace_num: int, owned: bool
) -> None:
    opened = _opened(
        tmp_path, workspace_num, path="core_n", spec="core", host_known=False
    )

    observed = classify_observed_open(opened, run)

    assert (observed is None) is owned
    if observed is not None:
        assert observed.same_project is None


@pytest.mark.parametrize("raw", [None, "", "eleven", "-1"])
@pytest.mark.parametrize("source", ["meta", "vcs_env", "marker"])
def test_unusable_number_is_recovered_from_the_run_binding(
    tmp_path: Path,
    run: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw: str | None,
    source: str,
) -> None:
    if raw is None:
        monkeypatch.delenv("SASE_AGENT_WORKSPACE_NUM")
    else:
        monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", raw)
    if source != "marker":
        (tmp_path / "demo_11/.sase/checkout.json").unlink()
    if source == "meta":
        monkeypatch.delenv("SASE_ACTIVE_PROJECT_DIR")
        meta = {"workspace_num": 11, "workspace_dir": str(tmp_path / "demo_11")}
        (run / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if source == "vcs_env":
        monkeypatch.setenv("SASE_GIT_WORKSPACE_NUM", "11")
    # Standing in the foreign checkout must not make it the run's own.
    monkeypatch.chdir(tmp_path / "demo_19")

    observed = classify_observed_open(_opened(tmp_path, 19), run)

    assert observed is not None
    assert observed.run_workspace_num == 11
    assert classify_observed_open(_opened(tmp_path, 11), run) is None


def test_metadata_for_a_checkout_the_run_left_is_ignored(
    tmp_path: Path, run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_AGENT_WORKSPACE_NUM")
    meta = {"workspace_num": 19, "workspace_dir": str(tmp_path / "demo_19")}
    (run / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    observed = classify_observed_open(_opened(tmp_path, 19), run)

    assert observed is not None
    assert observed.run_workspace_num == 11


def test_unknown_run_workspace_keeps_every_open_owned(
    tmp_path: Path, run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_AGENT_WORKSPACE_NUM")
    monkeypatch.delenv("SASE_ACTIVE_PROJECT_DIR")
    monkeypatch.chdir(tmp_path / "demo_19")

    for num in (0, 11, 19):
        assert classify_observed_open(_opened(tmp_path, num), run) is None


def test_broad_run_directory_does_not_own_managed_checkouts_below_it(
    tmp_path: Path, run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run bound to the user's home contains every workspace on the machine."""
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", "0")
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path))

    assert classify_observed_open(_opened(tmp_path, 19), run) is not None
    unmanaged = _opened(tmp_path, 19, path="sase/repos/external/gh/a/b")
    assert classify_observed_open(unmanaged, run) is None


def _record(path: Path, num: int, *, reason: str = "study") -> ObservedRepoRecord:
    return ObservedRepoRecord(
        name="core",
        kind="linked",
        workspace_dir=str(path),
        workspace_num=num,
        run_workspace_num=11,
        reason=reason,
        opened_at="2026-12-22T20:10:00+00:00",
    )


def test_records_are_keyed_by_checkout_path(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    first, second = tmp_path / "demo_19/core", tmp_path / "demo_18/core"

    record_observed_repo(artifacts, _record(first, 19))
    record_observed_repo(artifacts, _record(second, 18))
    record_observed_repo(artifacts, _record(first, 19, reason="look again"))

    records = observed_repo_records(artifacts)
    assert set(records) == {str(first), str(second)}
    assert records[str(first)] == _record(first, 19, reason="look again")
    assert records[str(second)] == _record(second, 18)


def test_external_record_round_trips_its_ref(tmp_path: Path) -> None:
    record = ObservedRepoRecord(
        name="gh:pallets/click",
        kind="external",
        workspace_dir=str(tmp_path / "click"),
        workspace_num=0,
        run_workspace_num=11,
        ref="gh:pallets/click",
    )

    record_observed_repo(tmp_path, record)

    assert observed_repo_records(tmp_path) == {str(tmp_path / "click"): record}


def test_observed_memory_prompted_round_trips_and_omits_false(tmp_path: Path) -> None:
    from sase._observed_repo_markers import mark_observed_repo_memory_prompted

    checkout = tmp_path / "demo_19" / "core"
    record_observed_repo(tmp_path, _record(checkout, 19))
    raw_before = json.loads(
        (tmp_path / OBSERVED_REPOS_FILENAME).read_text(encoding="utf-8")
    )
    assert "memory_prompted" not in raw_before["observed_repos"][str(checkout)]

    assert mark_observed_repo_memory_prompted(
        tmp_path, str(checkout), target_project="gh_me__core"
    )
    loaded = observed_repo_records(tmp_path)[str(checkout)]
    assert loaded.memory_prompted is True
    assert loaded.memory_target_project == "gh_me__core"


@pytest.mark.parametrize(
    "content",
    [
        None,
        "not json",
        "[]",
        '{"observed_repos": []}',
        '{"observed_repos": {"/w/core": {"name": "core", "kind": "primary"}}}',
        '{"observed_repos": {"/w/core": {"name": "core", "kind": "linked"}}}',
    ],
)
def test_unreadable_records_are_ignored(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / OBSERVED_REPOS_FILENAME).write_text(content, encoding="utf-8")

    assert observed_repo_records(tmp_path) == {}
    assert observed_repo_records(None) == {}
