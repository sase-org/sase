"""Tests for ``wait.results``, the records a waiting agent gets."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase.axe.run_agent_exec import _build_wait_namespace
from sase.axe.run_agent_phases import WaitRuntimeNamespace, resolve_wait_context
from sase.axe.run_agent_wait_results import build_wait_results
from sase.macro.workflow_executor_utils import create_jinja_env
from tests._agent_names_fixtures import make_agent

LAUNCH = "2026-05-06T01:00:00.000000Z"
OTHER_LAUNCH = "2026-05-01T01:00:00.000000Z"
FIELDS = {
    "name",
    "model",
    "outcome",
    "reply_path",
    "artifacts",
    "commits",
    "diffs",
    "plan_file",
    "vars",
}
PATCH = b"""\
diff --git a/a.txt b/a.txt
--- a/a.txt
+++ b/a.txt
@@ -1,3 +1,4 @@
 keep
---- old rule
+++ new rule
+added
 keep
"""

Launcher = Callable[..., Path]


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Launcher:
    """Create one finished agent of the reader's launch; keywords override it."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)

    def make(
        order: int,
        name: str,
        *,
        waits: tuple[str, ...] = (),
        launched: str | None = LAUNCH,
        meta: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Path:
        extra: dict[str, Any] = {"model": f"model-{order}", **(meta or {})}
        if launched is not None:
            extra["launch_submitted_at"] = launched
        if waits:
            extra["wait_for"] = list(waits)
        options: dict[str, Any] = {
            "done": True,
            "outcome": "completed",
            "response_path": f"~/.sase/chats/{name}.md",
            **kwargs,
        }
        return make_agent(
            tmp_path,
            "proj",
            f"202605060101{order:02}",
            name,
            extra_meta=extra,
            **options,
        )

    return make


def _names(results: list[dict[str, Any]]) -> list[str]:
    return [result["name"] for result in results]


def _record_commits(artifacts_dir: Path, *rows: dict[str, Any]) -> None:
    (artifacts_dir / "commit_results.json").write_text(json.dumps(rows))


def _save_diff(directory: Path, name: str, content: bytes = PATCH) -> dict[str, Any]:
    path = directory / name
    path.write_bytes(content)
    return {
        "method": "create_proposal",
        "repo_name": "main",
        "result": str(path),
        "diff_path": str(path),
        "diff_sha256": hashlib.sha256(content).hexdigest(),
    }


def test_chain_includes_indirect_agents_in_launch_order(
    launch: Launcher, tmp_path: Path
) -> None:
    launch(1, "research")
    launch(2, "build", waits=("research",))
    reader = launch(3, "land", waits=("build",), done=False)

    results = build_wait_results(["build"], reader_artifacts_dir=str(reader))

    assert _names(results) == ["research", "build"]
    assert all(set(result) == FIELDS for result in results)
    assert [result["model"] for result in results] == ["model-1", "model-2"]
    assert [result["outcome"] for result in results] == ["completed", "completed"]
    assert results[0]["reply_path"] == str(tmp_path / ".sase/chats/research.md")


def test_fork_lists_every_variant_once_with_shared_history(launch: Launcher) -> None:
    launch(1, "base")
    launch(2, "impl.opus", waits=("base",))
    launch(3, "impl.sonnet", waits=("base",))
    waits = ("impl.sonnet", "impl.opus")
    reader = launch(4, "land", waits=waits, done=False)

    results = build_wait_results(waits, reader_artifacts_dir=str(reader))

    assert _names(results) == ["base", "impl.opus", "impl.sonnet"]


def test_indirect_waits_stop_at_the_launch_boundary(launch: Launcher) -> None:
    launch(1, "ancient", launched=OTHER_LAUNCH)
    launch(2, "earlier", launched=OTHER_LAUNCH, waits=("ancient",))
    launch(3, "build", waits=("ancient",))
    waits = ("earlier", "build")
    reader = launch(4, "land", waits=waits, done=False)

    results = build_wait_results(waits, reader_artifacts_dir=str(reader))

    # A direct wait on earlier work still counts, but its history does not.
    assert _names(results) == ["earlier", "build"]


def test_a_relaunched_clan_member_still_belongs_to_the_launch(
    launch: Launcher,
) -> None:
    clan = {"agent_clan": "task", "agent_clan_generation": "20260506010101"}
    launch(1, "task.first", meta=clan)
    launch(3, "task.second", waits=("task.first",), launched=OTHER_LAUNCH, meta=clan)
    reader = launch(2, "task.land", waits=("task.second",), meta=clan, done=False)

    results = build_wait_results(["task.second"], reader_artifacts_dir=str(reader))

    assert _names(results) == ["task.first", "task.second"]


def test_a_forked_conversation_counts_as_a_dependency(launch: Launcher) -> None:
    source = launch(1, "draft")
    launch(2, "named")
    reader = launch(
        3,
        "land",
        done=False,
        meta={
            "wait_for_fork_sources": [
                {"name": "draft", "artifact_dir": str(source)},
                {"name": "named"},
            ]
        },
    )

    assert _names(build_wait_results([], reader_artifacts_dir=str(reader))) == [
        "draft",
        "named",
    ]


def test_session_is_one_entry_with_last_answer_and_all_commits(
    launch: Launcher, tmp_path: Path
) -> None:
    session = {"workflow_name": "impl", "agent_session": "impl"}
    child = {**session, "parent_timestamp": "20260506010101"}
    plan = launch(
        1,
        "impl--plan",
        role_suffix="--plan",
        meta={
            "plan_path": "~/.sase/plans/impl.md",
            "output_variables": {"kept": "plan", "changed": "plan"},
        },
        **session,
    )
    code = launch(
        2,
        "impl--code",
        role_suffix="--code",
        meta={"output_variables": {"changed": "code"}},
        **child,
    )
    launch(3, "impl--mon", role_suffix="--mon", outcome="monitored", **child)
    _record_commits(
        plan, {"method": "create_commit", "repo_name": "docs", "result": "a" * 40}
    )
    _record_commits(
        code,
        {
            "method": "create_commit",
            "repo_name": "main",
            "commit_sha": "b" * 40,
            "message": "fix: the cache\n\nBody",
        },
    )
    reader = launch(4, "land", waits=("impl",), done=False)

    [result] = build_wait_results(["impl"], reader_artifacts_dir=str(reader))

    assert result["name"] == "impl"
    assert result["model"] == "model-2"
    assert result["outcome"] == "completed"
    assert result["reply_path"] == str(tmp_path / ".sase/chats/impl--code.md")
    assert result["commits"] == [
        {"repo": "docs", "sha": "a" * 40, "subject": ""},
        {"repo": "main", "sha": "b" * 40, "subject": "fix: the cache"},
    ]
    assert result["plan_file"] == str(tmp_path / ".sase/plans/impl.md")
    assert result["vars"] == {"kept": "plan", "changed": "code"}
    # Waiting on one turn still describes the whole session, once.
    assert build_wait_results(
        ["impl--plan", "impl", "impl--code"], reader_artifacts_dir=str(reader)
    ) == [result]


def test_session_that_failed_last_keeps_its_last_answer(
    launch: Launcher, tmp_path: Path
) -> None:
    session = {"workflow_name": "impl", "agent_session": "impl"}
    launch(1, "impl--plan", role_suffix="--plan", **session)
    launch(
        2,
        "impl--code",
        role_suffix="--code",
        parent_timestamp="20260506010101",
        outcome="failed",
        **session,
    )

    [result] = build_wait_results(["impl"])

    assert result["outcome"] == "failed"
    assert result["reply_path"] == str(tmp_path / ".sase/chats/impl--plan.md")


def test_clan_gives_one_entry_per_agent_without_the_reader(launch: Launcher) -> None:
    clan = {"agent_clan": "team", "agent_clan_generation": "20260506010101"}
    session: dict[str, Any] = {
        "workflow_name": "team.a",
        "agent_session": "team.a",
        "meta": clan,
    }
    launch(1, "team.a--plan", role_suffix="--plan", **session)
    launch(2, "team.b", meta=clan)
    launch(
        3,
        "team.a--code",
        role_suffix="--code",
        parent_timestamp="20260506010101",
        **session,
    )
    reader = launch(4, "team.land", meta=clan, waits=("team",), done=False)

    results = build_wait_results(["team"], reader_artifacts_dir=str(reader))

    assert _names(results) == ["team.a", "team.b"]


def test_agent_with_no_output_has_empty_fields(launch: Launcher) -> None:
    quiet = launch(1, "quiet", response_path=None)
    (quiet / "commit_results.json").write_text("{not json")

    assert build_wait_results(["quiet", "missing"]) == [
        {
            "name": "quiet",
            "model": "model-1",
            "outcome": "completed",
            "reply_path": "",
            "artifacts": [],
            "commits": [],
            "diffs": [],
            "plan_file": "",
            "vars": {},
        }
    ]


def test_one_unreadable_record_leaves_the_other_fields(
    launch: Launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch(1, "a", meta={"output_variables": {"winner": "a"}})

    def fail(_groups: object) -> list[dict[str, Any]]:
        raise RuntimeError("index is stale")

    monkeypatch.setattr(
        "sase.core.artifact_context_query_facade.query_artifact_context", fail
    )

    [result] = build_wait_results(["a"])

    assert result["artifacts"] == []
    assert result["vars"] == {"winner": "a"}


def test_artifacts_match_wait_artifacts_and_supply_a_registered_plan(
    launch: Launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch(1, "a")

    def query(groups: Any) -> list[dict[str, Any]]:
        return [
            {"wait_name": group.wait_name, "kind": "plan", "path": "/plans/draft.md"}
            for group in groups
        ]

    monkeypatch.setattr(
        "sase.core.artifact_context_query_facade.query_artifact_context", query
    )
    namespace = WaitRuntimeNamespace(resolve_wait_context(["a"]))

    [result] = namespace.results

    assert result["artifacts"] == namespace.artifacts
    assert result["plan_file"] == "/plans/draft.md"


def test_diffs_and_commits_are_kept_apart(launch: Launcher, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    linked = workspace / "sase/repos/linked/plugin"
    linked.mkdir(parents=True)
    agent = launch(1, "a", meta={"workspace_dir": str(workspace)})
    saved = _save_diff(tmp_path, "main.diff")
    # Rows from hosts that predate per-repository names carry only the cwd.
    old_row = _save_diff(tmp_path, "plugin.diff", b"@@ -0,0 +1 @@\n+one\n")
    del old_row["repo_name"], old_row["diff_sha256"]
    changed = _save_diff(tmp_path, "changed.diff")
    Path(changed["diff_path"]).write_bytes(b"tampered")
    missing = {**saved, "diff_path": str(tmp_path / "gone.diff")}
    _record_commits(
        agent,
        saved,
        {**old_row, "cwd": str(linked)},
        changed,
        missing,
        {
            "method": "create_commit",
            "cwd": str(workspace),
            "result": "c" * 40,
            "superseded_by": "d" * 40,
        },
        {
            "method": "create_pull_request",
            "cwd": str(workspace),
            "result": "https://example.com/pull/1",
            "commit_sha": "d" * 40,
            "message": "feat: new",
            "diff_path": saved["diff_path"],
        },
        {"method": "sdd_commit", "repo_name": "beads", "result": "e" * 40},
    )

    [result] = build_wait_results(["a"])

    assert result["diffs"] == [
        {"repo": "main", "path": saved["diff_path"], "added": 2, "removed": 1},
        {"repo": "plugin", "path": old_row["diff_path"], "added": 1, "removed": 0},
    ]
    assert result["commits"] == [
        {"repo": "main", "sha": "d" * 40, "subject": "feat: new"}
    ]


def test_namespace_renders_results_once_and_only_on_use(
    launch: Launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch(1, "research", meta={"output_variables": {"files": ["a", "b"]}})
    launch(2, "build", waits=("research",))
    reader = launch(3, "land", waits=("build",), done=False)
    calls: list[object] = []

    def build(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append(args)
        return build_wait_results(*args, **kwargs)

    monkeypatch.setattr("sase.axe.run_agent_wait_results.build_wait_results", build)
    namespace = _build_wait_namespace(
        Mock(wait_context=resolve_wait_context(["build"]), artifacts_dir=str(reader))
    )
    env = create_jinja_env()

    env.from_string("{{ wait.chats }}").render(wait=namespace)
    assert calls == []
    template = "{% for r in wait.results %}{{ r.name }}={{ r.vars }};{% endfor %}"
    for _ in range(2):
        assert (
            env.from_string(template).render(wait=namespace)
            == 'research={"files":["a","b"]};build={};'
        )
    assert len(calls) == 1
