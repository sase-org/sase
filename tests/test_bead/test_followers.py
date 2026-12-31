"""``sase bead show`` and ``read`` list the agents that follow a bead."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.bead import followers as followers_module
from sase.bead._cli_detail_sections_followers import render_follower_lines
from sase.bead.changes.session import current_change_session, start_change_session
from sase.bead.changes.unread import start_finishing
from sase.bead.cli_detail_style import DetailPalette
from sase.bead.followers import BeadFollower, BeadFollowerView
from sase.core import time as core_time
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.artifact_context_query_facade import ArtifactContextProducerGroup
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from tests.monitor._fixtures import DEAD_PID, make_starter_agent
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

FIELDS = {
    "name",
    "state",
    "model",
    "started_at",
    "finished_at",
    "outcome",
    "tries",
    "waits_for",
    "summary",
    "reason",
    "refs",
    "more_refs",
    "unread",
    "finished_before",
    "results_hidden",
}


@dataclass
class Swarm:
    """A bead with an owner, and the runs of the agents that follow it."""

    world: BeadChangesWorld
    reports: dict[str, list[dict[str, Any]]]
    launched: int = 0

    def full(self, name: str) -> str:
        return f"{self.world.bead_id}.{name}"

    def member(
        self,
        name: str,
        model: str = "opus",
        *,
        minutes: int | None = None,
        waits: Sequence[str] = (),
        report: str | None = None,
        alive: bool = True,
        follows: bool = True,
        **meta: object,
    ) -> Path:
        """Launch one agent; it started *minutes* ago, or still waits."""
        full = self.full(name)
        if follows:
            self.world.start_following(full)
        now = _now()
        fields: dict[str, object] = {
            "model": model,
            "pid": os.getpid() if alive else DEAD_PID,
            "process_identity": process_identity_token(os.getpid()) if alive else None,
            "wait_for": [self.full(wait) for wait in waits],
            **meta,
        }
        if minutes is not None:
            fields["run_started_at"] = (now - timedelta(minutes=minutes)).isoformat()
        self.launched += 1
        run = Path(
            make_starter_agent(
                "proj", f"202612231200{self.launched:02}", full, **fields
            )
        )
        if minutes is None:
            waiting = {"waiting_for": fields["wait_for"]}
            (run / "waiting.json").write_text(json.dumps(waiting), encoding="utf-8")
        if report:
            self.reports[str(run)] = [_report(report)]
        self.world.as_person()
        return run

    def finish(
        self,
        name: str,
        run: Path,
        *,
        minutes_ago: float = 0,
        outcome: str = "completed",
        cutoff: bool = True,
        **done: object,
    ) -> None:
        """End an agent's run, saving what it must have read unless it died."""
        if cutoff:
            self.world.as_follower(self.full(name))
            session = current_change_session()
            assert session is not None
            start_finishing(session)
        ended = _now() - timedelta(minutes=minutes_ago)
        marker = {"outcome": outcome, "finished_at": ended.timestamp(), **done}
        (run / "done.json").write_text(json.dumps(marker), encoding="utf-8")
        self.world.as_person()

    def follower_reads(self, name: str, *extra: str) -> str:
        _index()
        self.world.as_follower(self.full(name))
        out, _ = self.world.read(*extra)
        return self._demo(out)

    def show(self, *extra: str) -> str:
        """Return what a person sees, with the bead's ID as ``demo-7``."""
        _index()
        self.world.as_person()
        bead = self.world.bead_id
        out, _ = self.world.run("show", bead, "--no-links", "-p", "never", *extra)
        return self._demo(out)

    def _demo(self, text: str) -> str:
        return text.replace(self.world.bead_id, "demo-7")


def _report(ref: str) -> dict[str, Any]:
    return {
        "ref": "file:explicit:abc",
        "label": ref,
        "explicit": True,
        "source_path": f"/w/sase/repos/research/{ref.partition(':')[2]}",
    }


def _now() -> datetime:
    """Return the real time, which the store stamps on changes too."""
    return datetime.now(core_time.get_timezone())


def _index() -> None:
    sase_projects_dir().mkdir(parents=True, exist_ok=True)
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def _section(text: str) -> str:
    """Return the FOLLOWERS section of a full bead view."""
    _, found, rest = text.partition("\nFOLLOWERS ")
    assert found, text
    return "FOLLOWERS " + rest.partition("\n\n")[0]


def _by_name(text: str) -> dict[str, dict[str, Any]]:
    rows = json.loads(text)["followers"]
    assert all(set(row) == FIELDS for row in rows)
    return {row["name"].removeprefix("demo-7."): row for row in rows}


@pytest.fixture
def swarm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Swarm:
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(core_time, "local_now", lambda: _now().replace(tzinfo=None))
    swarm = Swarm(world, {})

    def query(groups: Sequence[ArtifactContextProducerGroup]) -> list[dict[str, Any]]:
        return [
            {"wait_name": group.wait_name, **row}
            for group in groups
            for path in group.agent_artifacts_dirs
            for row in swarm.reports.get(path, ())
        ]

    monkeypatch.setattr(
        "sase.core.artifact_context_query_facade.query_artifact_context", query
    )
    world.person_notes("Keep the JSON shape.")
    world.as_agent()
    world.read()
    world.as_person()
    owner = swarm.full("plan")
    world.run("update", world.bead_id, "--status", "in_progress", "--assignee", owner)
    world.start_turn(owner)
    swarm.member(
        "plan", minutes=0, waits=("final",), follows=False, bead_id=world.bead_id
    )
    return swarm


def _running(swarm: Swarm) -> None:
    """Two researchers are done, the lead works, and two agents wait for it."""
    cdx = swarm.member("cdx", "gpt", minutes=20, report="research:demo__cdx.md")
    cld = swarm.member("cld", minutes=20, report="research:demo__cld.md")
    swarm.member("final", minutes=4, waits=("cdx", "cld"))
    swarm.member("image", waits=("final",))
    swarm.member("linker", waits=("image", "final"))
    swarm.finish("cdx", cdx, minutes_ago=14)
    swarm.world.person_notes("Sort by date.")
    swarm.follower_reads("cld")
    swarm.finish("cld", cld, minutes_ago=7)


def test_a_running_swarm(swarm: Swarm) -> None:
    _running(swarm)

    assert _section(swarm.show()) == (
        "FOLLOWERS (5)   2 done · 1 working · 2 waiting\n"
        "  ✓ cdx      gpt    6m   (no summary)\n"
        "                         research:demo__cdx.md\n"
        "  ✓ cld      opus  13m   (no summary)\n"
        "                         research:demo__cld.md\n"
        "  ● final    opus   4m   has not read note 2\n"
        "  ○ image                waits for final\n"
        "  ○ linker               waits for image, final\n"
        "  Finished before note 2: cdx"
    )


def test_json_has_full_names_and_change_ids(swarm: Swarm) -> None:
    _running(swarm)

    out = swarm.show("--format", "json")
    rows = _by_name(out)
    note_id = json.loads(out)["issue"]["notes"][1]["id"]

    assert list(rows) == ["cdx", "cld", "final", "image", "linker"]
    assert rows["cdx"]["name"] == "demo-7.cdx"
    assert (rows["cdx"]["state"], rows["cdx"]["outcome"]) == ("done", "done")
    assert rows["cdx"]["refs"] == ["research:demo__cdx.md"]
    assert (rows["cdx"]["unread"], rows["cdx"]["finished_before"]) == ([], [note_id])
    assert (rows["final"]["state"], rows["final"]["outcome"]) == ("working", None)
    assert (rows["final"]["unread"], rows["final"]["finished_at"]) == ([note_id], None)
    assert rows["linker"]["waits_for"] == ["demo-7.image", "demo-7.final"]
    assert rows["linker"]["started_at"] is None
    assert not any(row["results_hidden"] for row in rows.values())


def test_a_finished_swarm_with_commits_diffs_and_many_references(
    swarm: Swarm, tmp_path: Path
) -> None:
    run = swarm.member("build", minutes=125, report="research:demo.md")
    swarm.reports[str(run)] += [
        {**_report("continuation-portable:agent-delta")},
        {**_report("Notes on the build"), "ref": "file:explicit:f00"},
        {**_report("research:found.md"), "explicit": False},
    ]
    diff = tmp_path / "change.diff"
    diff.write_text("--- a\n+++ b\n", encoding="utf-8")
    rows = [
        {"method": "create_commit", "repo_name": repo, "commit_sha": sha * 40}
        for repo, sha in (("main", "a"), ("sase-core", "b"), ("research", "c"))
    ]
    rows.append({"method": "create_proposal", "diff_path": str(diff)})
    (run / "commit_results.json").write_text(json.dumps(rows), encoding="utf-8")
    swarm.finish("build", run)

    assert _section(swarm.show()) == (
        "FOLLOWERS (1)   1 done\n"
        "  ✓ build   opus  2h 5m   (no summary)\n"
        "                          research:demo.md\n"
        "                          file:explicit:f00\n"
        "                          stitch:aaaaaaaaaaaa\n"
        "                          stitch:sase-core@bbbbbbbbbbbb\n"
        "                          +1 more"
    )
    refs = _by_name(swarm.show("--format", "json"))["build"]["refs"]
    assert refs[-1].endswith("change.diff")
    assert len(refs) == 5


def test_a_failed_member_shows_its_reason(swarm: Swarm) -> None:
    run = swarm.member("gem", "gemini", minutes=9)
    swarm.finish("gem", run, outcome="failed", error="\nQuota exceeded\nTraceback")
    swarm.member("dead", minutes=9, alive=False)

    assert _section(swarm.show()) == (
        "FOLLOWERS (2)   2 failed\n"
        "  ✗ gem    gemini  9m   Quota exceeded\n"
        "  ✗ dead   opus         ended without finishing"
    )


def test_a_retried_member_is_one_row(swarm: Swarm) -> None:
    first = swarm.member("gem", "gemini", minutes=9)
    swarm.finish("gem", first, minutes_ago=6, outcome="failed", error="Quota exceeded")
    second = swarm.member("gem.r0", "gemini", minutes=5, report="research:gem.md")
    swarm.finish("gem.r0", second)
    swarm.member("final", waits=("gem",))

    assert _section(swarm.show()) == (
        "FOLLOWERS (2)   1 done · 1 waiting\n"
        "  ✓ gem     gemini  9m   (no summary) · 2 tries\n"
        "                         research:gem.md\n"
        "  ○ final                waiting to start"
    )


def test_a_member_that_ended_without_reading_a_note(swarm: Swarm) -> None:
    ignored = swarm.member("cdx", "gpt", minutes=9)
    killed = swarm.member("cld", minutes=9)
    swarm.finish("cld", killed, minutes_ago=5, outcome="stopped", cutoff=False)
    swarm.world.person_notes("Sort by date.")
    swarm.world.run("update", swarm.world.bead_id, "--title", "New title")
    swarm.finish("cdx", ignored)

    assert _section(swarm.show()) == (
        "FOLLOWERS (2)   1 done · 1 stopped\n"
        "  ✓ cdx   gpt   9m   (no summary)\n"
        "  ■ cld   opus  4m   stopped\n"
        "  Finished before note 2 and the title edit: cld\n"
        "  Finished without reading note 2 and the title edit: cdx"
    )


def test_a_working_researcher_sees_only_its_own_results(swarm: Swarm) -> None:
    cdx = swarm.member("cdx", "gpt", minutes=9, report="research:demo__cdx.md")
    gem = swarm.member("gem", "gemini", minutes=9)
    swarm.finish("cdx", cdx, minutes_ago=3)
    swarm.finish("gem", gem, minutes_ago=3, outcome="failed", error="Quota exceeded")
    swarm.member("cld", minutes=9)
    swarm.member("grk", minutes=9)
    swarm.world.person_notes("Sort by date.")

    out = swarm.follower_reads("cld")

    assert out.startswith("You follow demo-7. demo-7.plan returns it.\n\nChanged since")
    assert _section(out) == (
        "FOLLOWERS (4)   1 done · 1 failed · 2 working\n"
        "  ✓ cdx   gpt     6m   (hidden while you work)\n"
        "  ✗ gem   gemini  6m   (hidden while you work)\n"
        "  ● cld   opus    9m\n"
        "  ● grk   opus    9m   (hidden while you work) · has not read note 2\n"
        "  Finished before note 2: cdx, gem"
    )
    rows = _by_name(swarm.follower_reads("cld", "--format", "json"))
    assert [name for name, row in rows.items() if row["results_hidden"]] == [
        "cdx",
        "gem",
        "grk",
    ]
    assert (rows["cdx"]["refs"], rows["cdx"]["state"]) == ([], "done")
    assert rows["gem"]["reason"] is None


def test_a_member_sees_what_it_waits_for_directly_or_not(swarm: Swarm) -> None:
    _running(swarm)

    rows = _by_name(swarm.follower_reads("image", "--format", "json"))

    assert rows["cdx"]["refs"] == ["research:demo__cdx.md"]
    assert [name for name, row in rows.items() if row["results_hidden"]] == ["linker"]


def test_a_follower_without_a_record_still_sees_only_its_waits(swarm: Swarm) -> None:
    cdx = swarm.member("cdx", minutes=9, report="research:demo__cdx.md")
    swarm.finish("cdx", cdx)
    swarm.member("late", minutes=1, follows=False)

    assert _by_name(swarm.follower_reads("late", "--format", "json"))["cdx"][
        "results_hidden"
    ]


@pytest.mark.parametrize("reader", ["plan", "coder"])
def test_the_owner_and_later_agents_see_everything(swarm: Swarm, reader: str) -> None:
    cdx = swarm.member("cdx", minutes=9, report="research:demo__cdx.md")
    swarm.finish("cdx", cdx)
    _index()
    swarm.world.as_agent(swarm.full(reader))

    out, _ = swarm.world.read()

    assert "research:demo__cdx.md" in _section(out)
    assert "You follow" not in out


def test_an_agent_that_took_the_bead_over_is_no_follower(swarm: Swarm) -> None:
    swarm.member("cdx", minutes=9)
    swarm.member("cld", minutes=9)
    swarm.world.as_agent(swarm.full("cld"))
    start_change_session(artifacts_dir=None, workspace_dir=swarm.world.agent_store)

    assert list(_by_name(swarm.show("--format", "json"))) == ["cdx"]


def test_a_member_whose_run_record_is_gone(swarm: Swarm) -> None:
    swarm.world.start_following(swarm.full("old"))

    assert _section(swarm.show()) == (
        "FOLLOWERS (1)   1 unknown\n  - old        (its run record is gone)"
    )


def test_a_bead_without_followers_prints_no_section(swarm: Swarm) -> None:
    assert "FOLLOWERS" not in swarm.show()
    assert "followers" not in json.loads(swarm.show("--format", "json"))


class _ReadLinks:
    """A link store that holds one audited read of the bead by each agent."""

    def __init__(self, bead_id: str, names: Sequence[str]) -> None:
        self.rows = [
            {
                "source_ref": f"agent:{name}",
                "target_ref": f"bead:{bead_id}",
                "relation": "read",
                "description": "Read the task",
                "origin": "read",
                "created_by": name,
                "created_at": "2026-12-23T12:00:00Z",
                "uses": 1,
            }
            for name in names
        ]

    def load_artifact_rows(self, _ref: str, **_kwargs: object) -> list[dict[str, Any]]:
        return self.rows


def _show_with_links(swarm: Swarm) -> str:
    _index()
    swarm.world.as_person()
    out, _ = swarm.world.run("show", swarm.world.bead_id, "-p", "never")
    return swarm._demo(out)


def test_a_finished_eight_agent_bead_prints_no_more_than_before(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded example: an owner and seven followers that all finished.

    Without the followers' records the same bead prints as it did before agents
    could follow one, so that is what the new view has to fit into.
    """
    names = ("cdx", "cld", "grk", "gem", "final", "image", "linker")
    runs = {
        name: swarm.member(name, minutes=20, report=f"research:demo__{name}.md")
        for name in names
    }
    for name in ("cdx", "cld", "grk"):
        swarm.follower_reads(name)
        swarm.finish(name, runs[name], minutes_ago=14)
    swarm.world.person_notes("Sort by date.")
    for name in ("gem", "final", "image"):
        swarm.follower_reads(name)
        swarm.finish(name, runs[name], minutes_ago=2)
    swarm.finish("linker", runs["linker"], minutes_ago=1)
    swarm.world.as_agent(swarm.full("plan"))
    swarm.world.read()
    # A turn of the owner and a retry of a follower count too.
    readers = [swarm.full(name) for name in ("plan", *names)]
    readers += [swarm.full("plan--1"), swarm.full("cdx.r0"), "someone-else"]
    store = _ReadLinks(swarm.world.bead_id, readers)
    monkeypatch.setattr(
        "sase.bead.cli_detail_links._optional_artifact_link_store", lambda: store
    )

    after = _show_with_links(swarm)
    for path in swarm.world.ledger_files():
        if json.loads(path.read_text(encoding="utf-8")).get("role") == "follower":
            path.unlink()
    before = _show_with_links(swarm)

    assert "FOLLOWERS" not in before
    assert "REFERENCED BY (11)\n" in before
    assert "REFERENCED BY (1)   10 reads by the owner and followers left out\n" in after
    assert "read-by · agent:someone-else" in after
    assert "read-by · agent:demo-7." not in after
    (note,) = [line for line in after.splitlines() if line.startswith("  #2 · ")]
    assert " · Read by 3 of 7 followers · 3 finished before it" in note
    assert len(after.splitlines()) <= len(before.splitlines())


def test_the_bead_still_shows_when_its_followers_cannot_be_read(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    swarm.member("cdx", minutes=9)

    def fail(*_args: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(followers_module, "_followers", fail)

    assert "Worked bead" in swarm.show()
    assert "Could not list who follows bead" in caplog.text


def test_references_that_the_view_left_out_are_counted_too() -> None:
    row = BeadFollower(
        "demo-7.a\x1b[31m", "done", summary="Order\x1b by date", refs=("r:1",) * 6
    )
    view = BeadFollowerView("demo-7", (row, BeadFollower("b", "done", more_refs=3)))

    lines = render_follower_lines(view, palette=DetailPalette(enabled=False))

    assert "+2 more" in lines[7]
    assert "+3 more" in lines[9]
    assert "Order by date" in lines[2]
    assert "\x1b" not in "".join(lines)
