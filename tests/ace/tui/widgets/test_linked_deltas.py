"""Tests for linked-repository delta computation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase._observed_repo_markers import ObservedRepoRecord, record_observed_repo
from sase.ace.patch.models import DeltaEntry, DeltaLineStats
from sase.ace.tui.models.agent import Agent, AgentType, LinkedRepoMetadata
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import (
    build_detail_header_summary,
    build_header_text,
)
from sase.linked_repos import record_opened_external_repo, record_opened_linked_repo
from sase.ace.tui.widgets.file_panel import _linked_deltas as linked_deltas_mod
from sase.ace.tui.widgets.file_panel._messages import (
    linked_slot_id,
    linked_slot_repo_name,
)


class _FakeLinkedDiffProvider:
    def __init__(
        self,
        *,
        changes_by_workspace: dict[str, str | None],
        diff_by_workspace: dict[str, str],
    ) -> None:
        self.changes_by_workspace = changes_by_workspace
        self.diff_by_workspace = diff_by_workspace
        self.has_changes_calls: list[str] = []
        self.diff_calls: list[str] = []

    def has_local_changes(self, cwd: str) -> tuple[bool, str | None]:
        self.has_changes_calls.append(cwd)
        return (True, self.changes_by_workspace.get(cwd))

    def diff_with_untracked(
        self,
        cwd: str,
        *,
        timeout: int = 10,
    ) -> tuple[bool, str | None]:
        del timeout
        self.diff_calls.append(cwd)
        return (True, self.diff_by_workspace.get(cwd, ""))


@pytest.fixture(autouse=True)
def _clear_linked_delta_caches() -> None:
    linked_deltas_mod._linked_diff_text_cache.clear()
    linked_deltas_mod._linked_delta_cache.clear()
    linked_deltas_mod._selected_agent_linked_delta_cache.clear()
    linked_deltas_mod._selected_agent_cache_monotonic.clear()


def _agent(
    *,
    status: str = "RUNNING",
    linked_repos: tuple[LinkedRepoMetadata, ...] = (),
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="linked-deltas",
        project_file="/tmp/linked-deltas.sase",
        status=status,
        start_time=datetime(2026, 6, 20, 12, 0),
        raw_suffix="20260620120000",
        linked_repos=linked_repos,
    )


def _repo(
    name: str,
    workspace_dir: Path,
) -> LinkedRepoMetadata:
    return LinkedRepoMetadata(
        name=name,
        workspace_dir=str(workspace_dir),
    )


def _patch_provider(
    monkeypatch: pytest.MonkeyPatch,
    provider: _FakeLinkedDiffProvider,
    *,
    wall_time: float = 1_700_000_000.0,
    monotonic: float = 50.0,
) -> None:
    monkeypatch.setattr(
        linked_deltas_mod,
        "resolve_vcs_provider_for_live_diff",
        lambda _workspace_dir: provider,
    )
    monkeypatch.setattr(
        linked_deltas_mod,
        "git_index_signature_for_live_diff",
        lambda _workspace_dir: None,
    )
    monkeypatch.setattr(linked_deltas_mod.time, "time", lambda: wall_time)
    monkeypatch.setattr(linked_deltas_mod.time, "monotonic", lambda: monotonic)


def test_compute_linked_delta_groups_filters_and_dedupes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = tmp_path / "sase-core"
    nvim = tmp_path / "sase-nvim"
    static = tmp_path / "static"
    clean = tmp_path / "clean"
    for path in (core, nvim, static, clean):
        path.mkdir()
    missing = tmp_path / "missing"
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={
            str(core): " M crates/core/src/lib.rs",
            str(nvim): "?? plugin.lua",
            str(static): None,
            str(clean): None,
        },
        diff_by_workspace={
            str(core): """diff --git a/crates/core/src/lib.rs b/crates/core/src/lib.rs
--- a/crates/core/src/lib.rs
+++ b/crates/core/src/lib.rs
@@ -1 +1,2 @@
 old
+new
""",
            str(nvim): """diff --git a/plugin.lua b/plugin.lua
new file mode 100644
--- /dev/null
+++ b/plugin.lua
@@ -0,0 +1 @@
+vim.g.sase = true
""",
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent(
        linked_repos=(
            _repo("sase-core", core),
            _repo("sase-static", static),
            _repo("sase-missing", missing),
            _repo("sase-clean", clean),
            _repo("sase-core", core),
            _repo("sase-nvim", nvim),
        )
    )

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [group.repo_name for group in groups] == ["sase-core", "sase-nvim"]
    assert groups[0].entries == (
        DeltaEntry(
            path="crates/core/src/lib.rs",
            change_type="M",
            line_stats=DeltaLineStats(added=1),
        ),
    )
    assert groups[0].diff_text == provider.diff_by_workspace[str(core)]
    assert groups[0].fetched_at is not None
    assert groups[1].entries == (
        DeltaEntry(
            path="plugin.lua",
            change_type="A",
            line_stats=DeltaLineStats(added=1),
        ),
    )
    assert groups[1].diff_text == provider.diff_by_workspace[str(nvim)]
    assert groups[1].fetched_at is not None
    assert provider.has_changes_calls == [str(core), str(static), str(clean), str(nvim)]
    assert provider.diff_calls == [str(core), str(nvim)]
    assert linked_deltas_mod.get_cached_linked_delta_groups(agent) == groups


def test_compute_linked_delta_groups_filters_root_commit_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = tmp_path / "sase-core"
    core.mkdir()
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(core): " M src/lib.rs\n?? commit_message.md"},
        diff_by_workspace={
            str(core): """diff --git a/commit_message.md b/commit_message.md
new file mode 100644
--- /dev/null
+++ b/commit_message.md
@@ -0,0 +1 @@
+temporary message
diff --git a/src/lib.rs b/src/lib.rs
--- a/src/lib.rs
+++ b/src/lib.rs
@@ -1 +1,2 @@
 old
+new
""",
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent(linked_repos=(_repo("sase-core", core),))

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [group.repo_name for group in groups] == ["sase-core"]
    assert groups[0].entries == (
        DeltaEntry(
            path="src/lib.rs",
            change_type="M",
            line_stats=DeltaLineStats(added=1),
        ),
    )
    assert linked_deltas_mod.get_cached_linked_delta_groups(agent) == groups

    header, _ = build_header_text(agent, summary=build_detail_header_summary(agent))

    assert "Deltas:\n" in header.plain
    assert "commit_message.md" not in header.plain
    assert "    ~ src/lib.rs  +1\n" in header.plain


def test_compute_linked_delta_groups_skips_terminal_agents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = tmp_path / "sase-core"
    core.mkdir()

    def fail_provider(_workspace_dir: str) -> Any:
        raise AssertionError("terminal agent should not probe linked repos")

    monkeypatch.setattr(
        linked_deltas_mod,
        "resolve_vcs_provider_for_live_diff",
        fail_provider,
    )
    agent = _agent(status="DONE", linked_repos=(_repo("sase-core", core),))
    linked_deltas_mod._selected_agent_linked_delta_cache[agent.identity] = (
        linked_deltas_mod.LinkedDeltaGroup(
            repo_name="sase-core",
            workspace_dir=str(core),
            entries=(DeltaEntry(path="stale.py", change_type="M"),),
        ),
    )

    assert linked_deltas_mod.compute_linked_delta_groups(agent) == ()
    assert linked_deltas_mod.get_cached_linked_delta_groups(agent) == ()


def test_should_refresh_linked_delta_groups_is_memory_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = tmp_path / "sase-core"
    core.mkdir()
    agent = _agent(linked_repos=(_repo("sase-core", core),))
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(core): None},
        diff_by_workspace={},
    )
    _patch_provider(monkeypatch, provider, monotonic=10.0)

    assert linked_deltas_mod.should_refresh_linked_delta_groups(agent) is True
    assert linked_deltas_mod.compute_linked_delta_groups(agent) == ()
    assert linked_deltas_mod.should_refresh_linked_delta_groups(agent) is False

    monkeypatch.setattr(linked_deltas_mod.time, "monotonic", lambda: 12.0)
    assert linked_deltas_mod.should_refresh_linked_delta_groups(agent) is True


def test_compute_linked_delta_groups_includes_opened_workspace_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    opened_workspace = tmp_path / "sase-core_9"
    artifacts_dir.mkdir()
    opened_workspace.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    record_opened_linked_repo(
        "sase-core",
        str(opened_workspace),
        reason="inspect linked repo",
        opened_at="2026-07-07T16:00:00+00:00",
    )
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(opened_workspace): " M src/lib.rs"},
        diff_by_workspace={
            str(opened_workspace): """diff --git a/src/lib.rs b/src/lib.rs
--- a/src/lib.rs
+++ b/src/lib.rs
@@ -1 +1 @@
-old
+new
""",
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent()
    agent.artifacts_dir = str(artifacts_dir)

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [group.repo_name for group in groups] == ["sase-core"]
    assert groups[0].entries == (
        DeltaEntry(
            path="src/lib.rs",
            change_type="M",
            line_stats=DeltaLineStats(modified=1),
        ),
    )
    assert provider.has_changes_calls == [str(opened_workspace)]


def test_compute_linked_delta_groups_includes_sidecar_clone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "sase_9"
    beads = workspace / "sase" / "repos" / "beads"
    (beads / ".git").mkdir(parents=True)
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(beads): "?? issues.jsonl"},
        diff_by_workspace={
            str(beads): """diff --git a/issues.jsonl b/issues.jsonl
new file mode 100644
--- /dev/null
+++ b/issues.jsonl
@@ -0,0 +1 @@
+{"id":"sase-1"}
""",
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent()
    agent.workspace_dir = str(workspace)

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [group.repo_name for group in groups] == ["beads"]
    assert groups[0].entries == (
        DeltaEntry(
            path="issues.jsonl",
            change_type="A",
            line_stats=DeltaLineStats(added=1),
        ),
    )
    assert provider.has_changes_calls == [str(beads)]


def test_compute_linked_delta_groups_includes_custom_sidecar_role(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.sdd.store import SddStore

    workspace = tmp_path / "sase_9"
    plans = workspace / "sase" / "repos" / "plans"
    designs = workspace / "sase" / "repos" / "designs"
    (designs / ".git").mkdir(parents=True)
    store = SddStore(
        "sidecar_repos",
        plans,
        plans,
        sidecar_dirs={"designs": designs},
    )
    monkeypatch.setattr(
        "sase.sdd.store.resolve_sdd_store",
        lambda *_args: store,
    )
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(designs): "?? 202607/system.md"},
        diff_by_workspace={
            str(designs): """diff --git a/202607/system.md b/202607/system.md
new file mode 100644
--- /dev/null
+++ b/202607/system.md
@@ -0,0 +1 @@
+# System design
"""
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent()
    agent.workspace_dir = str(workspace)

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [group.repo_name for group in groups] == ["designs"]
    assert provider.has_changes_calls == [str(designs)]


def test_opened_workspace_uses_recorded_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    opened_workspace = tmp_path / "sase-core_9"
    artifacts_dir.mkdir()
    opened_workspace.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    record_opened_linked_repo(
        "sase-core",
        str(opened_workspace),
        reason="manual open",
        opened_at="2026-07-07T16:00:00+00:00",
    )

    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(opened_workspace): None},
        diff_by_workspace={str(opened_workspace): ""},
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent(
        linked_repos=(
            LinkedRepoMetadata(
                name="sase-core",
                workspace_dir=str(opened_workspace),
            ),
        )
    )
    agent.artifacts_dir = str(artifacts_dir)

    assert linked_deltas_mod.compute_linked_delta_groups(agent) == ()
    assert linked_deltas_mod.linked_agent_file_change_hint(agent) is False
    assert provider.has_changes_calls == [str(opened_workspace)]


def test_compute_external_delta_group_preserves_kind_and_canonical_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    external = (
        tmp_path / "sase_9" / "sase" / "repos" / "external" / "gh" / "pallets" / "click"
    )
    artifacts_dir.mkdir()
    external.mkdir(parents=True)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    canonical_name = "gh:pallets/click"
    record_opened_external_repo(
        canonical_name,
        str(external),
        reason="port option parsing",
        opened_at="2026-07-13T18:00:00+00:00",
    )
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(external): " M src/core.py"},
        diff_by_workspace={
            str(external): """diff --git a/src/core.py b/src/core.py
--- a/src/core.py
+++ b/src/core.py
@@ -1 +1 @@
-old
+new
"""
        },
    )
    _patch_provider(monkeypatch, provider)
    agent = _agent()
    agent.artifacts_dir = str(artifacts_dir)

    groups = linked_deltas_mod.compute_linked_delta_groups(agent)

    assert [(group.repo_name, group.kind) for group in groups] == [
        (canonical_name, "external")
    ]
    slot = linked_slot_id(canonical_name)
    assert linked_slot_repo_name(slot) == canonical_name


def test_ttl_keyed_caches_stay_bounded_across_many_refresh_ticks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sase-zn.9.3 heap attribution: a repeated-refresh regression.

    ``_linked_diff_text_cache``/``_linked_delta_cache`` keys include a TTL
    bucket that changes every second, so a stale key is never looked up
    again. Before this fix neither dict had a cap, so a long session with
    linked repos grew both by roughly one entry per repo per second.
    """
    changes: dict[str, str | None] = {}
    diffs: dict[str, str] = {}
    repos = []
    for i in range(4):
        repo_dir = tmp_path / f"repo-{i}"
        repo_dir.mkdir()
        repos.append(_repo(f"repo-{i}", repo_dir))
        changes[str(repo_dir)] = f" M file-{i}.py"
        diffs[str(repo_dir)] = (
            f"diff --git a/file-{i}.py b/file-{i}.py\n"
            f"--- a/file-{i}.py\n+++ b/file-{i}.py\n@@ -1 +1 @@\n-old\n+new\n"
        )
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace=changes, diff_by_workspace=diffs
    )
    agent = _agent(linked_repos=tuple(repos))

    tick_count = linked_deltas_mod._LINKED_DELTA_CACHE_MAX * 4
    for tick in range(tick_count):
        wall_time = 1_700_000_000.0 + tick * linked_deltas_mod.DIFF_CACHE_TTL_SECONDS
        _patch_provider(monkeypatch, provider, wall_time=wall_time)
        linked_deltas_mod.compute_linked_delta_groups(agent)

    assert (
        0
        < len(linked_deltas_mod._linked_diff_text_cache)
        <= linked_deltas_mod._LINKED_DELTA_CACHE_MAX
    )
    assert (
        0
        < len(linked_deltas_mod._linked_delta_cache)
        <= linked_deltas_mod._LINKED_DELTA_CACHE_MAX
    )


def test_selected_agent_cache_evicts_least_recently_used_not_oldest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repeatedly-selected agent must survive eviction, not the first one.

    ``_selected_agent_linked_delta_cache``/``_selected_agent_cache_monotonic``
    are keyed by agent identity and never pruned when an agent disappears.
    Plain oldest-inserted eviction would drop the hot agent -- the very
    first identity ever computed -- before any of the cold, one-shot
    agents that follow it. LRU eviction keeps it alive because every
    recompute refreshes its recency.
    """
    core = tmp_path / "core"
    core.mkdir()
    provider = _FakeLinkedDiffProvider(
        changes_by_workspace={str(core): " M lib.rs"},
        diff_by_workspace={
            str(core): (
                "diff --git a/lib.rs b/lib.rs\n"
                "--- a/lib.rs\n+++ b/lib.rs\n@@ -1 +1 @@\n-old\n+new\n"
            )
        },
    )
    _patch_provider(monkeypatch, provider)
    hot_agent = _agent(linked_repos=(_repo("core", core),))
    linked_deltas_mod.compute_linked_delta_groups(hot_agent)

    cache_max = linked_deltas_mod._LINKED_DELTA_CACHE_MAX
    for i in range(cache_max * 2):
        # Re-touch the hot agent every other iteration while many cold,
        # never-repeated agent identities cycle through the cache.
        linked_deltas_mod.compute_linked_delta_groups(hot_agent)
        cold_agent = Agent(
            agent_type=hot_agent.agent_type,
            cl_name="linked-deltas",
            project_file="/tmp/linked-deltas.sase",
            status="RUNNING",
            start_time=hot_agent.start_time,
            raw_suffix=f"cold-{i}",
            linked_repos=(_repo("core", core),),
        )
        linked_deltas_mod.compute_linked_delta_groups(cold_agent)

    assert hot_agent.identity in linked_deltas_mod._selected_agent_linked_delta_cache
    assert hot_agent.identity in linked_deltas_mod._selected_agent_cache_monotonic
    assert len(linked_deltas_mod._selected_agent_linked_delta_cache) <= cache_max


def test_observed_workspace_changes_are_not_the_agents_deltas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    own = tmp_path / "demo_11" / "sase-core"
    foreign = tmp_path / "demo_19" / "sase-core"
    for directory in (artifacts_dir, own, foreign):
        directory.mkdir(parents=True)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    record_opened_linked_repo("sase-core", str(own))
    record_observed_repo(
        artifacts_dir,
        ObservedRepoRecord(
            name="sase-core",
            kind="linked",
            workspace_dir=str(foreign),
            workspace_num=19,
            run_workspace_num=11,
        ),
    )
    agent = _agent()
    agent.artifacts_dir = str(artifacts_dir)

    candidates = linked_deltas_mod._eligible_linked_workspace_candidates(agent)

    assert [candidate.workspace_dir for candidate in candidates] == [str(own)]
