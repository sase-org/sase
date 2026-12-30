"""Memory-read status marker tests for the WORKSPACES context lane."""

from __future__ import annotations

from dataclasses import replace

import pytest
from rich.text import Text

from sase.ace.patch.models import DeltaEntry, DeltaLineStats
from sase.ace.tui.memory_reads import MAX_KEPT_READS, MemoryReadDisplayEvent
from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.ace.tui.widgets.file_panel._linked_deltas import LinkedDeltaGroup
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.ace.tui.widgets.prompt_panel._agent_context_common import (
    COLOR_WORKSPACE_MEMORY_READ,
    COLOR_WORKSPACE_MEMORY_UNREAD,
    COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED,
)
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from tests.ace.tui.widgets._agent_context_helpers import (
    pin_context_timezone,
    span_style_for,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_memory_reads_helpers import make_memory_read_event

_BOB = "gh_demo__bob-cli"
_FLEET = "gh_demo__fleet"


@pytest.fixture(autouse=True)
def _pin_env(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_context_timezone(monkeypatch)
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget(_BOB, "bob-cli", accent="#CA545A"),
            ProjectTagTarget(_FLEET, "fleet", accent="#6F8312"),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_opened_workspaces.peek_project_tag_catalog",
        lambda: catalog,
    )


def _read(
    *,
    read_id: str,
    timestamp: str,
    target_project: str | None = None,
    target_root: str | None = None,
    canonical_path: str = "AGENTS.md",
    resolved_path: str = "",
    scope_origin: tuple[tuple[str, str], ...] = (),
) -> MemoryReadDisplayEvent:
    event = replace(
        make_memory_read_event(
            canonical_path=canonical_path,
            timestamp=timestamp,
            read_id=read_id,
            resolved_path=resolved_path,
        ),
        project="dev",
        target_project=target_project,
        target_kind="project" if target_project else None,
        target_root=target_root,
        scope_origin=scope_origin,
    )
    return MemoryReadDisplayEvent(event=event)


def _workspace(
    *,
    name: str,
    workspace_dir: str,
    kind: str = "external",
    opened_at: str = "2026-07-17T12:40:58+00:00",
    reason: str = "inspect repo",
    observed: bool = False,
    workspace_num: int | None = None,
    memory_prompted: bool = True,
    memory_target_project: str | None = None,
) -> OpenedWorkspaceDisplayEvent:
    return OpenedWorkspaceDisplayEvent(
        name=name,
        workspace_dir=workspace_dir,
        reason=reason,
        opened_at=opened_at,
        kind="external" if kind == "external" else "linked",
        observed=observed,
        workspace_num=workspace_num,
        memory_prompted=memory_prompted,
        memory_target_project=memory_target_project,
    )


def test_memory_read_marker_matches_beyond_five_visible_reads_and_uses_earliest() -> (
    None
):
    bob_dir = "/workspace/dev_3/sase/repos/external/projects/bob-cli"
    filler_reads = tuple(
        _read(
            read_id=f"local-{idx}",
            timestamp=f"2026-07-17T12:5{idx}:00+00:00",
            canonical_path=f"note_{idx}.md",
        )
        for idx in range(7)
    )
    bob_later = _read(
        read_id="bob-2",
        timestamp="2026-07-17T12:45:10+00:00",
        target_project=_BOB,
        target_root=bob_dir,
        canonical_path="docs.md",
    )
    bob_first = _read(
        read_id="bob-1",
        timestamp="2026-07-17T12:41:07+00:00",
        target_project=_BOB,
        target_root=bob_dir,
        canonical_path="AGENTS.md",
    )
    text = Text()
    append_agent_context_section(
        text,
        opened_workspaces=(
            _workspace(
                name="bob-cli",
                workspace_dir=bob_dir,
                memory_target_project=_BOB,
            ),
        ),
        memory_reads=(*filler_reads, bob_later, bob_first),
    )

    assert "memory read 12:41" in text.plain
    assert span_style_for(text, "memory read 12:41") == COLOR_WORKSPACE_MEMORY_READ


def test_memory_read_matches_by_project_key_even_when_read_used_registered_checkout() -> (
    None
):
    text = Text()
    append_agent_context_section(
        text,
        opened_workspaces=(
            _workspace(
                name="bob-cli",
                workspace_dir="/workspace/dev_3/sase/repos/external/projects/bob-cli",
                memory_target_project=_BOB,
            ),
        ),
        memory_reads=(
            _read(
                read_id="bob-reg",
                timestamp="2026-07-17T12:38:00+00:00",
                target_project=_BOB,
                target_root="/primary/bob-cli",
            ),
        ),
    )

    assert "memory read 12:38" in text.plain


def test_memory_not_read_is_dim_when_unchanged_and_amber_when_changed_by_delta() -> (
    None
):
    fleet_dir = "/workspace/dev_3/sase/repos/external/projects/fleet"
    core_dir = "/workspace/dev_3/sase/repos/linked/sase-core"
    text = Text()
    append_agent_context_section(
        text,
        opened_workspaces=(
            _workspace(
                name="sase-core",
                workspace_dir=core_dir,
                kind="linked",
                memory_target_project="sase-core",
            ),
            _workspace(
                name="fleet",
                workspace_dir=fleet_dir,
                kind="external",
                memory_target_project=_FLEET,
            ),
        ),
        linked_delta_groups=(
            LinkedDeltaGroup(
                repo_name="sase-core",
                workspace_dir=core_dir,
                entries=(
                    DeltaEntry(
                        path="crates/sase_core/src/lib.rs",
                        change_type="M",
                        line_stats=DeltaLineStats(modified=3),
                    ),
                ),
                kind="linked",
            ),
        ),
    )

    lines = [line for line in text.plain.splitlines() if "memory not read" in line]
    assert len(lines) == 2
    assert "sase-core" in lines[0]
    assert "fleet" in lines[1]

    core_start = text.plain.index("memory not read")
    fleet_start = text.plain.index("memory not read", core_start + 1)
    core_styles = [
        str(span.style)
        for span in text.spans
        if span.start <= core_start and span.end >= core_start + len("memory not read")
    ]
    fleet_styles = [
        str(span.style)
        for span in text.spans
        if span.start <= fleet_start
        and span.end >= fleet_start + len("memory not read")
    ]
    assert core_styles == [COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED]
    assert fleet_styles == [COLOR_WORKSPACE_MEMORY_UNREAD]


def test_memory_not_read_turns_amber_when_agent_committed_to_opened_repo() -> None:
    bob_dir = "/workspace/dev_3/sase/repos/external/projects/bob-cli"
    agent = make_agent(
        workspace_dir="/workspace/dev_3",
        step_output={
            "meta_commits": [
                {
                    "sha": "111111111111",
                    "message": "fix: primary change",
                    "cwd": "/workspace/dev_3",
                },
                {
                    "sha": "222222222222",
                    "message": "fix: bob queue change",
                    "repo_name": "bob-cli",
                    "repo_kind": "external",
                    "cwd": bob_dir,
                },
            ]
        },
    )
    text = Text()
    append_agent_context_section(
        text,
        agent=agent,
        opened_workspaces=(
            _workspace(
                name="bob-cli",
                workspace_dir=bob_dir,
                memory_target_project=_BOB,
            ),
            _workspace(
                name="fleet",
                workspace_dir="/workspace/dev_3/sase/repos/external/projects/fleet",
                memory_target_project=_FLEET,
            ),
        ),
    )

    bob_pos = text.plain.index("memory not read")
    fleet_pos = text.plain.index("memory not read", bob_pos + 1)
    assert [
        str(span.style)
        for span in text.spans
        if span.start <= bob_pos and span.end >= bob_pos + len("memory not read")
    ] == [COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED]
    assert [
        str(span.style)
        for span in text.spans
        if span.start <= fleet_pos and span.end >= fleet_pos + len("memory not read")
    ] == [COLOR_WORKSPACE_MEMORY_UNREAD]


def test_observed_open_shows_marker_but_never_turns_amber() -> None:
    core_dir = "/workspace/dev_19/sase/repos/linked/sase-core"
    agent = make_agent(
        workspace_dir="/workspace/dev_3",
        step_output={
            "meta_commits": [
                {
                    "sha": "333333333333",
                    "message": "fix: own core change",
                    "repo_name": "sase-core",
                    "repo_kind": "linked",
                    "cwd": "/workspace/dev_3/sase/repos/linked/sase-core",
                }
            ]
        },
    )
    text = Text()
    append_agent_context_section(
        text,
        agent=agent,
        opened_workspaces=(
            _workspace(
                name="sase-core",
                workspace_dir=core_dir,
                kind="linked",
                observed=True,
                workspace_num=19,
                memory_target_project="sase-core",
            ),
        ),
    )

    assert "#19 read-only · memory not read" in text.plain
    assert span_style_for(text, "memory not read") == COLOR_WORKSPACE_MEMORY_UNREAD


def test_full_read_list_with_no_match_stays_silent_but_match_still_shows() -> None:
    fleet_dir = "/workspace/dev_3/sase/repos/external/projects/fleet"
    bob_dir = "/workspace/dev_3/sase/repos/external/projects/bob-cli"
    fifty_unrelated = tuple(
        _read(
            read_id=f"local-{idx}",
            timestamp=f"2026-07-17T12:{idx // 60:02d}:{idx % 60:02d}+00:00",
            canonical_path=f"note_{idx}.md",
        )
        for idx in range(MAX_KEPT_READS)
    )
    text_miss = Text()
    append_agent_context_section(
        text_miss,
        opened_workspaces=(
            _workspace(
                name="fleet",
                workspace_dir=fleet_dir,
                memory_target_project=_FLEET,
            ),
        ),
        memory_reads=fifty_unrelated,
    )
    assert "memory not read" not in text_miss.plain
    assert "memory read" not in text_miss.plain

    fifty_with_last_match = (
        *fifty_unrelated[:-1],
        _read(
            read_id="bob-50th",
            timestamp="2026-07-17T12:41:07+00:00",
            target_project=_BOB,
            target_root=bob_dir,
        ),
    )
    text_hit = Text()
    append_agent_context_section(
        text_hit,
        opened_workspaces=(
            _workspace(
                name="bob-cli",
                workspace_dir=bob_dir,
                memory_target_project=_BOB,
            ),
        ),
        memory_reads=fifty_with_last_match,
    )
    assert "memory read 12:41" in text_hit.plain


def test_non_prompted_and_unready_memory_lane_stay_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase._project_display_cache.load_project_display_snapshot",
        lambda *_: pytest.fail("WORKSPACES render must not load projects from disk"),
    )
    text_old = Text()
    append_agent_context_section(
        text_old,
        opened_workspaces=(
            _workspace(
                name="sase-plans",
                workspace_dir="/workspace/dev_3/sase/repos/plans",
                kind="linked",
                memory_prompted=False,
            ),
        ),
    )
    assert "memory not read" not in text_old.plain
    assert "memory read" not in text_old.plain

    text_pending = Text()
    append_agent_context_section(
        text_pending,
        opened_workspaces=(
            _workspace(
                name="fleet",
                workspace_dir="/workspace/dev_3/sase/repos/external/projects/fleet",
                memory_target_project=_FLEET,
            ),
        ),
        ready_lanes=frozenset({"workspaces"}),
    )
    assert "memory not read" not in text_pending.plain
    assert "memory read" not in text_pending.plain


def test_home_only_read_does_not_satisfy_opened_repo() -> None:
    fleet_dir = "/workspace/dev_3/sase/repos/external/projects/fleet"
    text = Text()
    append_agent_context_section(
        text,
        opened_workspaces=(
            _workspace(
                name="fleet",
                workspace_dir=fleet_dir,
                memory_target_project=_FLEET,
            ),
        ),
        memory_reads=(
            _read(
                read_id="home-1",
                timestamp="2026-07-17T12:41:00+00:00",
                canonical_path="vault.md",
                resolved_path="/home/user/sase/memory/vault.md",
                scope_origin=(("vault.md", "home"),),
            ),
        ),
    )

    assert "memory not read" in text.plain
    assert "memory read 12:41" not in text.plain
