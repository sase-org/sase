"""``sase agent index gc`` against real stores, alone and racing a cleanup."""

from __future__ import annotations

import argparse
import json
import threading

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents
from sase.agents.cli_index import handle_agents_index

from .helpers import DismissalStores, forbid, identity

ROOT, CHILD = "20261201090000", "20261201090100"
B, C, D = "20261201090200", "20261201090300", "20261201090400"
ROOT_ROW = identity("root", ROOT)


def _seed(stores: DismissalStores) -> None:
    """A dismissed two-member session, a bundle-only dismissal, and two agents."""
    stores.add_artifact("root", ROOT, agent_session="root")
    stores.add_artifact("child", CHILD, agent_session="root", parent_timestamp=ROOT)
    for name, suffix in (("b", B), ("c", C), ("d", D)):
        stores.add_artifact(name, suffix)
    stores.add_bundle("b", B)
    stores.build_index()
    add_dismissed_agents({ROOT_ROW})
    assert stores.full_sync().synced
    assert stores.visible() == {C, D}


def _gc(stores: DismissalStores) -> None:
    handle_agents_index(
        argparse.Namespace(
            index_subcommand="gc",
            index_path=str(stores.index),
            projects_root=str(stores.projects),
            json=True,
        )
    )


@pytest.mark.parametrize("paused_in", ["archive_check", "after_source_reads"])
def test_dismissal_and_wipe_during_gc_both_survive(
    stores: DismissalStores,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    paused_in: str,
) -> None:
    _seed(stores)
    paused, resume = threading.Event(), threading.Event()
    seam = (
        "verify_dismissed_bundle_source"
        if paused_in == "archive_check"
        else "read_dismissed_projection_inputs"
    )
    original = getattr(lifecycle, seam)

    def pause_first_call() -> object:
        result = original()
        if not paused.is_set():
            paused.set()
            assert resume.wait(30)
        return result

    monkeypatch.setattr(lifecycle, seam, pause_first_call)
    gc = threading.Thread(target=_gc, args=(stores,))
    gc.start()
    try:
        assert paused.wait(30)
        # A paused gc holds no lock, so both of these finish now.
        assert stores.cleanup(identity("c", C)).synced
        assert stores.wipe(ROOT_ROW).synced
    finally:
        resume.set()
        gc.join(30)

    assert not gc.is_alive()
    assert stores.visible() == {ROOT, CHILD, D}
    # The dismissed "c" and the bundle of "b".
    assert json.loads(capsys.readouterr().out)["rows_hidden"] == 2
    assert not stores.full_sync(force=True).changed


def test_small_update_right_after_gc_runs_no_full_sync(
    stores: DismissalStores,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed(stores)

    _gc(stores)

    payload = json.loads(capsys.readouterr().out)
    assert payload["rows_hidden"] == 2
    assert payload["dismissed_agent_session_rows_backfilled"] == 1
    # The two identities and the back-filled session member.
    assert payload["dismissed_rows_replaced"] == 3
    assert stores.state().baseline_ready
    forbid(monkeypatch, "_sync_projection")
    assert stores.cleanup(identity("c", C)).changed
    assert stores.visible() == {D}


def test_gc_says_why_the_dismissed_agents_were_not_synced(
    stores: DismissalStores, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(stores)
    rows = stores.row_count()
    stores.dismissed_file.write_text("{", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        _gc(stores)

    assert excinfo.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "the dismissed agents file is unreadable" in output.err
    assert stores.row_count() == rows
