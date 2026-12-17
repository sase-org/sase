"""Hosted agent metadata belongs to a matched run, never to event identity."""

from __future__ import annotations

import json
from pathlib import Path
import shlex
import sys
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.file_hooks.engine import dispatch_file_hook_events, emit_file_hook_events
from sase.file_hooks.runner import execute_batch
from sase.sdd.hosted_links import HostedLinkResolver

from .helpers import event, hook, init_repo

_NAME = "research.9n.final"
_URL = f"https://github.com/org/prj--agents/blob/main/sessions/alice.host.{_NAME}.md"


def _payload(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    # Leave checkout and store resolution in place, including the sidecar prefix.
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd", lambda cwd: "prj"
    )
    resolver = MagicMock(spec=HostedLinkResolver)
    resolver.agent_url.return_value = _URL
    monkeypatch.setattr(
        "sase.sdd.hosted_links.hosted_link_resolver", lambda *a, **kw: resolver
    )
    return resolver


def test_batch_looks_up_only_named_matches_once(
    tmp_path: Path, resolver: MagicMock
) -> None:
    repo = init_repo(tmp_path)
    path = emit_file_hook_events(
        [
            event(repo, "a.md", agent_name=_NAME),
            event(repo, "b.md", agent_name=_NAME),
            event(repo, "c.md", agent_name="  "),
            event(repo, "d.md"),
            event(repo, "e.md", agent_name="unmatched", cause="other"),
        ],
        hooks=[hook("render", causes=("user",))],
        popen=MagicMock(),
    )
    assert path is not None
    runs = _payload(path)["runs"]
    assert [run["agent_url"] for run in runs] == [_URL, _URL, None, None]
    assert runs[0]["agent_name"] == _NAME
    resolver.agent_url.assert_called_once_with(_NAME)
    resolver.snapshot_agent_name_registry.assert_called_once_with()


def test_unmatched_commit_skips_lookup(tmp_path: Path, resolver: MagicMock) -> None:
    result = dispatch_file_hook_events(
        [event(init_repo(tmp_path), agent_name=_NAME)],
        hooks=[hook("render", agent_name_globs=("other.*",))],
        commit_sha="a" * 40,
        producer="commit",
        popen=MagicMock(),
    )
    assert result.outcome == "no_match"
    assert not resolver.method_calls


@pytest.mark.parametrize("error", [RuntimeError("boom"), TimeoutError("slow")])
@pytest.mark.parametrize("method", ["snapshot_agent_name_registry", "agent_url"])
def test_lookup_failure_preserves_name_and_dispatch(
    tmp_path: Path, resolver: MagicMock, method: str, error: Exception
) -> None:
    repo = init_repo(tmp_path)
    getattr(resolver, method).side_effect = error
    path = emit_file_hook_events(
        [event(repo, agent_name=_NAME), event(repo, "other.md", agent_name="other")],
        hooks=[hook("render")],
        popen=MagicMock(),
    )
    assert path is not None
    runs = _payload(path)["runs"]
    assert [(r["agent_name"], r["agent_url"]) for r in runs] == [
        (_NAME, None),
        ("other", None),
    ]
    resolver.snapshot_agent_name_registry.assert_called_once_with()
    if method == "snapshot_agent_name_registry":
        resolver.agent_url.assert_not_called()


def test_reconciliation_and_replay_preserve_one_original_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolver: MagicMock
) -> None:
    repo = init_repo(tmp_path)
    monkeypatch.setenv("SASE_FILE_HOOK_AGENT", "stale")
    monkeypatch.setenv("SASE_FILE_HOOK_AGENT_URL", "https://stale.example/page")
    code = shlex.quote(
        "import os, sys, pathlib; "
        "with_path = pathlib.Path(sys.argv[1]); "
        "with_path.open('a').write('|'.join(os.environ['SASE_FILE_HOOK_' + k] "
        "for k in ('PROJECT', 'AGENT', 'AGENT_URL')) + '\\n')"
    )
    hooks = [hook("record", f"{shlex.quote(sys.executable)} -c {code}")]
    events = [event(repo, agent_name=_NAME, project="Display Name")]
    spawn = MagicMock()
    first = dispatch_file_hook_events(
        events, hooks=hooks, commit_sha="c" * 40, producer="commit", popen=spawn
    )
    assert first.outcome == "batch_dispatched"
    assert first.batch_path is not None
    path = Path(first.batch_path)
    stored = _payload(path)
    resolver.agent_url.return_value = None
    second = dispatch_file_hook_events(
        events, hooks=hooks, commit_sha="c" * 40, producer="finalizer", popen=spawn
    )
    assert second.outcome == "batch_already_present"
    assert second.batch_id == first.batch_id
    assert _payload(path) == stored
    spawn.assert_called_once()
    assert execute_batch(path) == 0
    assert execute_batch(path) == 0
    resolver.agent_url.assert_called_once_with(_NAME)
    assert (repo / "report.md").read_text() == f"Display Name|{_NAME}|{_URL}\n"
    log = Path(_payload(path)["runs"][0]["log_path"]).read_text()
    assert f"agent_url: {_URL}" in log.splitlines()


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, [None, None]),
        ({"agent_url": _URL}, [None, None]),
        ({"agent_name": "  ", "agent_url": _URL}, [None, None]),
        ({"agent_name": _NAME}, [_NAME, None]),
        ({"agent_name": _NAME, "agent_url": "http://example.org/x"}, [_NAME, None]),
        ({"agent_name": _NAME, "agent_url": 7}, [_NAME, None]),
    ],
)
def test_legacy_and_incomplete_batches_never_inherit_agent_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, object],
    expected: list[str | None],
) -> None:
    monkeypatch.setenv("SASE_FILE_HOOK_AGENT", "stale")
    monkeypatch.setenv("SASE_FILE_HOOK_AGENT_URL", "https://stale.example/page")
    code = shlex.quote(
        "import json, os; print(json.dumps([os.getenv('SASE_FILE_HOOK_AGENT'), "
        "os.getenv('SASE_FILE_HOOK_AGENT_URL')]))"
    )
    path = emit_file_hook_events(
        [event(init_repo(tmp_path))],
        hooks=[hook("show", f"{shlex.quote(sys.executable)} -c {code}")],
        popen=MagicMock(),
    )
    assert path is not None
    payload = _payload(path)
    run = payload["runs"][0]
    del run["agent_name"], run["agent_url"]
    run.update(fields)
    path.write_text(json.dumps(payload))
    assert execute_batch(path) == 0
    log = Path(_payload(path)["runs"][0]["log_path"]).read_text()
    assert json.loads(log.splitlines()[-1]) == expected
    assert "agent_url:" not in log
