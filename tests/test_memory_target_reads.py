"""Tests for looking up every read of one project's memory."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.core.project_lifecycle_wire import (
    PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
    ProjectRecordWire,
)
from sase.memory import target_reads
from sase.memory.read_log import (
    READ_LOG_SCHEMA_VERSION,
    MemoryReadEvent,
    append_memory_read_event,
    is_foreign_memory_read,
    memory_read_log_path,
    memory_read_owner,
)
from sase.memory.target_reads import (
    MemoryReadTarget,
    home_memory_read_target,
    memory_read_target_for_project,
    query_memory_target_reads,
)


def _record(
    key: str, name: str, *, aliases: tuple[str, ...] = (), state: str = "enabled"
) -> ProjectRecordWire:
    return ProjectRecordWire(
        schema_version=PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
        project_name=key,
        project_dir=f"/projects/{key}",
        project_file=f"/projects/{key}/{key}.sase",
        # A spec-backed record: the alias map skips projects without a spec.
        archive_file=f"/projects/{key}/{key}-archive.sase",
        workspace_dir=None,
        state=state,
        state_explicit=False,
        system_managed=False,
        active_claim_count=0,
        launchable=True,
        aliases=list(aliases),
        display_name=name,
    )


def _event(read_id: str, **fields: object) -> MemoryReadEvent:
    event = MemoryReadEvent(
        schema_version=READ_LOG_SCHEMA_VERSION,
        id=read_id,
        timestamp="2026-12-29T10:00:00+00:00",
        project="dev",
        cwd="/work/dev",
        canonical_path="docs.md",
        resolved_path="",
        agent_name="alpha",
        agent_source="SASE_AGENT_NAME",
        artifacts_dir=None,
        reason="Need docs",
        byte_count=1,
        frontmatter_stripped=True,
        resolved_targets=("docs.md",),
    )
    return replace(event, **fields)  # type: ignore[arg-type]


def _use_records(monkeypatch: pytest.MonkeyPatch, *records: ProjectRecordWire) -> None:
    monkeypatch.setattr(
        target_reads, "registered_project_records", lambda: list(records)
    )


@pytest.mark.parametrize("ref", ["gh_acme__fleet", "fleet", "+fleet", "Tailnet"])
def test_renamed_project_keeps_its_old_folder(
    monkeypatch: pytest.MonkeyPatch, ref: str
) -> None:
    _use_records(
        monkeypatch,
        _record("gh_acme__fleet", "fleet", aliases=("tailnet",)),
        _record("gh_acme__tailnet", "tailnet-old", state="disabled"),
    )
    target = memory_read_target_for_project(ref)
    assert target.label == "fleet"
    assert target.keys == ("gh_acme__fleet", "fleet", "tailnet", "gh_acme__tailnet")


def test_a_reused_name_belongs_to_the_project_that_uses_it_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_records(
        monkeypatch,
        _record("gh_acme__fleet", "fleet", aliases=("tailnet",)),
        _record("gh_acme__tailnet", "tailnet"),
    )
    assert memory_read_target_for_project("fleet").keys == ("gh_acme__fleet", "fleet")


def test_unregistered_name_is_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_records(monkeypatch)
    assert memory_read_target_for_project("some-core") == MemoryReadTarget(
        keys=("some-core",), label="some-core", registered=False
    )


def test_home_target_skips_a_folder_name_a_project_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "bryan")
    monkeypatch.setattr(target_reads, "get_use_chezmoi", lambda: True)
    monkeypatch.setattr(target_reads, "CHEZMOI_HOME", str(tmp_path / "dotfiles"))
    _use_records(monkeypatch)
    assert home_memory_read_target().keys == ("home", "bryan", "dotfiles")
    _use_records(monkeypatch, _record("gh_acme__dotfiles", "dotfiles"))
    target = memory_read_target_for_project("home")
    assert target.keys == ("home", "bryan")
    assert target.home


def test_query_returns_shared_models_for_both_directions() -> None:
    foreign = _event(
        "foreign",
        target_project="bob",
        target_kind="external",
        target_root="/work/bob",
    )
    append_memory_read_event(foreign, log_path=memory_read_log_path("dev"))
    append_memory_read_event(_event("own"), log_path=memory_read_log_path("bob"))

    bob = MemoryReadTarget(keys=("bob",), label="bob")
    found = query_memory_target_reads(bob)
    by_id = {read.event.id: read for read in found.reads}
    assert by_id["foreign"].event == foreign
    assert by_id["foreign"].reader_project == "dev"
    assert by_id["foreign"].foreign and not by_id["own"].foreign
    assert found.outgoing == ()

    (summary,) = found.summaries
    assert (summary.owner, summary.read_count) == ("bob", 2)
    assert [(r.project, r.read_count) for r in summary.foreign_readers] == [("dev", 1)]
    short = query_memory_target_reads(bob, summary_only=True)
    assert short.reads == ()
    assert short.summaries == found.summaries

    dev = query_memory_target_reads(MemoryReadTarget(keys=("dev",), label="dev"))
    assert dev.reads == ()
    assert [read.owner for read in dev.outgoing] == ["bob"]


def test_owner_of_a_target() -> None:
    home = _event("home", scope_origin=(("tailnet.md", "home"),))
    assert memory_read_owner(home, "tailnet.md") == "home"
    assert memory_read_owner(home, "docs.md") == "dev"
    assert not is_foreign_memory_read(home)
    foreign = _event("foreign", target_project="bob")
    assert memory_read_owner(foreign, "docs.md") == "bob"
    assert is_foreign_memory_read(foreign)
