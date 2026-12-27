"""Checking clones against origin, using only local bare repos as remotes."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from sase.main.stats_handler_project import handle_stats_project
from sase.project_display_names import ProjectRefDisplaySnapshot
from sase.stats.loader import load_statistics_view
from sase.stats.project import ProjectStatsQuery, load_project_stats, refresh
from sase.stats.project import loader as project_loader
from sase.stats.project.models import ProjectStatsRepoFreshness
from sase.stats.project.request import _DEFAULT_REF_CANDIDATES, ProjectStatsRequest
from sase.stats.project.view import ProjectStatsView
from sase.stats.ranges import StatsRange
from tests.main.parser_cli_helpers import parse_sase_args

_RANGE = StatsRange(0, 4_000_000_000, "all", "All")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class _Lab:
    """Clones whose origins are bare repos under one temporary directory."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def clone(self, name: str, *, branch: str = "main") -> Path:
        """Create a one-commit origin and a clone that is level with it."""
        origin = self.root / f"{name}.git"
        writer = self.root / f"{name}-writer"
        clone = self.root / name
        for path in (origin, writer):
            path.mkdir()
        _git(origin, "init", "-q", "--bare", "-b", branch)
        _git(writer, "init", "-q", "-b", branch)
        _git(writer, "remote", "add", "origin", str(origin))
        self.push(name)
        _git(self.root, "clone", "-q", str(origin), str(clone))
        return clone

    def push(self, name: str, *, tag: str | None = None) -> str:
        """Add one commit to the origin from another machine.

        The message names the repo: equal commits would count once across repos.
        """
        writer = self.root / f"{name}-writer"
        _git(writer, "commit", "-q", "--allow-empty", "-m", f"feat: {name}")
        if tag:
            _git(writer, "tag", tag)
        _git(writer, "push", "-q", "--tags", "origin", "HEAD")
        return _git(writer, "rev-parse", "HEAD")

    def hang(self, clone: Path) -> None:
        """Point origin at a server that accepts the call and never answers."""
        script = self.root / "hang.sh"
        script.write_text("#!/bin/sh\nexec sleep 60\n")
        script.chmod(0o755)
        _git(clone, "config", "core.sshCommand", str(script))
        _git(clone, "remote", "set-url", "origin", "ssh://host.invalid/repo")

    def refuse(self, clone: Path, message: str = "Connection refused") -> None:
        """Point origin at a server that fails at once with ``message``."""
        script = self.root / f"{clone.name}-refuse.sh"
        script.write_text(f"#!/bin/sh\necho 'ssh: {message}' >&2\nexit 255\n")
        script.chmod(0o755)
        _git(clone, "config", "core.sshCommand", str(script))
        _git(clone, "remote", "set-url", "origin", "ssh://host.invalid/repo")

    def request(self, projects: dict[str, Sequence[Path]]) -> ProjectStatsRequest:
        return ProjectStatsRequest(
            data={
                "schema_version": 1,
                "start_ts": _RANGE.start_ts,
                "end_ts": _RANGE.end_ts,
                "now_ts": int(time.time()),
                "timezone": "UTC",
                "facets": ["output"],
                "cache_dir": str(self.root / "cache"),
                "include_run_only_projects": False,
                "projects": [
                    {
                        "key": key,
                        "label": key,
                        "state": "enabled",
                        "selection": "always",
                        "code_repos": [
                            {
                                "id": f"primary:{path.name}",
                                "name": path.name,
                                "kind": "primary",
                                "path": str(path),
                                "ref_candidates": list(_DEFAULT_REF_CANDIDATES),
                            }
                            for path in paths
                        ],
                        "plan_store": {"storage": "local", "plans_dir": "."},
                    }
                    for key, paths in projects.items()
                ],
            },
            refs=ProjectRefDisplaySnapshot(),
            issues=(),
        )


@pytest.fixture
def lab(tmp_path: Path) -> _Lab:
    return _Lab(tmp_path)


class _GitSpy:
    """Record each git command, optionally faking the fetch result."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fake_fetch: Callable[[Callable[[], Any], int], Any] | None = None
        real = refresh._git

        def spy(path: str, args: Sequence[str], timeout: float) -> Any:
            self.calls.append(tuple(args))
            if args[0] == "fetch" and self.fake_fetch is not None:
                return self.fake_fetch(lambda: real(path, args, timeout), self.fetches)
            return real(path, args, timeout)

        monkeypatch.setattr(refresh, "_git", spy)

    @property
    def fetches(self) -> int:
        return sum(call[0] == "fetch" for call in self.calls)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _GitSpy:
    return _GitSpy(monkeypatch)


def _exit(code: int) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], code, stdout="", stderr="")


def _load(request: ProjectStatsRequest) -> ProjectStatsView:
    query = ProjectStatsQuery(range=_RANGE)
    return load_project_stats(query, facets={"output"}, machine="t", request=request)


def _report(request: ProjectStatsRequest, mode: str = "check") -> ProjectStatsView:
    result = refresh.refresh_project_repos(request, mode)  # type: ignore[arg-type]
    return refresh.confirm_project_refresh(_load(result.request), result)


def _commits(view: ProjectStatsView) -> list[int | None]:
    return [p.output.commits if p.output else None for p in view.projects]


def _rows(view: ProjectStatsView) -> dict[str, ProjectStatsRepoFreshness]:
    assert view.freshness is not None
    return {row.repo: row for row in view.freshness.repos}


def _stats(
    monkeypatch: pytest.MonkeyPatch, request: ProjectStatsRequest, *argv: str
) -> int:
    monkeypatch.setattr(
        "sase.main.stats_handler_project.prepare_project_stats", lambda query: request
    )
    return handle_stats_project(parse_sase_args(["stats", "project", *argv]))


def test_downloaded_commits_count_when_the_head_alias_is_missing(lab: _Lab) -> None:
    clone = lab.clone("alpha")
    lab.push("alpha")
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "remote", "set-head", "origin", "--delete")

    view = _load(lab.request({"alpha": [clone]}))

    assert _commits(view) == [2]
    assert _git(clone, "rev-list", "--count", "HEAD") == "1"


def test_clone_behind_origin_is_fetched_once_and_named(lab: _Lab, spy: _GitSpy) -> None:
    clone = lab.clone("alpha")
    tip = lab.push("alpha")
    progress: list[tuple[int, int]] = []

    result = refresh.refresh_project_repos(
        lab.request({"alpha": [clone]}),
        "check",
        on_progress=lambda total, done: progress.append((total, done)),
    )
    view = refresh.confirm_project_refresh(_load(result.request), result)

    assert spy.fetches == 1
    assert _commits(view) == [2]
    assert view.freshness is not None
    assert view.freshness.status == "confirmed"
    row = _rows(view)["alpha"]
    assert (row.status, row.branch) == ("updated", "main")
    assert row.remote_commit == row.counted_commit == tip
    assert progress == [(1, 0), (1, 1)]


def test_current_clone_skips_the_fetch_unless_forced(lab: _Lab, spy: _GitSpy) -> None:
    request = lab.request({"alpha": [lab.clone("alpha")]})

    assert _rows(_report(request))["alpha"].status == "current"
    assert spy.fetches == 0
    assert _rows(_report(request, "fetch"))["alpha"].status == "current"
    assert spy.fetches == 1


def test_failed_fetch_is_confirmed_when_the_commit_arrived(
    lab: _Lab, spy: _GitSpy
) -> None:
    clone = lab.clone("alpha")
    lab.push("alpha")

    def fetch_then_fail(run: Callable[[], Any], _count: int) -> Any:
        run()
        return _exit(1)

    spy.fake_fetch = fetch_then_fail
    view = _report(lab.request({"alpha": [clone]}))

    assert spy.fetches == 1
    assert _commits(view) == [2]
    assert _rows(view)["alpha"].status == "updated"


@pytest.mark.parametrize(
    ("codes", "status", "reason"),
    [((1, None), "updated", None), ((1, 1), "unconfirmed", "fetch failed")],
)
def test_failed_fetch_retries_once_only_while_the_commit_is_absent(
    lab: _Lab,
    spy: _GitSpy,
    codes: tuple[int | None, ...],
    status: str,
    reason: str | None,
) -> None:
    clone = lab.clone("alpha")
    lab.push("alpha")

    def fetch(run: Callable[[], Any], count: int) -> Any:
        code = codes[count - 1]
        return run() if code is None else _exit(code)

    spy.fake_fetch = fetch
    row = _rows(_report(lab.request({"alpha": [clone]})))["alpha"]

    assert spy.fetches == 2
    assert (row.status, row.reason) == (status, reason)


def test_older_git_retries_without_the_modern_options(lab: _Lab, spy: _GitSpy) -> None:
    clone = lab.clone("alpha")
    lab.push("alpha")
    spy.fake_fetch = lambda run, count: _exit(129) if count == 1 else run()

    assert _rows(_report(lab.request({"alpha": [clone]})))["alpha"].status == "updated"

    modern, plain = [call for call in spy.calls if call[0] == "fetch"]
    dropped = {"--no-write-fetch-head", "--no-auto-maintenance"}
    assert dropped <= set(modern)
    assert not dropped & set(plain)
    assert "--no-tags" in plain


def test_hung_remote_ends_within_the_limit_and_marks_only_its_totals(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(refresh, "_CHECK_ASK_SECONDS", 0.5)
    slow, good = lab.clone("slow"), lab.clone("good")
    lab.hang(slow)
    request = lab.request({"one": [slow], "two": [good]})

    started = time.monotonic()
    view = _report(request)
    assert time.monotonic() - started < 20

    assert view.freshness is not None
    assert view.freshness.status == "partial"
    rows = _rows(view)
    assert (rows["slow"].status, rows["slow"].reason) == ("unconfirmed", "timed out")
    assert rows["good"].status == "current"
    assert _commits(view) == [1, 1]
    assert view.unconfirmed_repo_ids("one") == {"primary:slow"}
    assert view.unconfirmed_repo_ids("two") == frozenset()

    assert _stats(monkeypatch, request, "-g", "project", "-f", "markdown") == 0
    out = capsys.readouterr().out
    assert "| one | ≥1 |" in out
    assert "| two | 1 |" in out
    assert "| total | ≥2 |" in out
    assert "⚠ Commit counts may be low · slow not checked (timed out)" in out
    assert "Run again, or use -F to wait longer" in out


def test_every_remote_failing_is_one_offline_line_and_exit_zero(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clones = [lab.clone("alpha"), lab.clone("beta")]
    for clone in clones:
        lab.refuse(clone)

    assert _stats(monkeypatch, lab.request({"one": clones}), "-f", "markdown") == 0

    out = capsys.readouterr().out
    assert out.count("Offline") == 1
    assert "⚠ Offline · counts come from local copies" in out
    assert "**OUTPUT** ≥" in out
    assert "may be low" not in out


@pytest.mark.parametrize("reason", ["timed out", "unreachable"])
def test_one_lone_timeout_is_not_called_offline(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setattr(refresh, "_CHECK_ASK_SECONDS", 0.5)
    clone = lab.clone("alpha")
    if reason == "timed out":
        lab.hang(clone)
    else:
        lab.refuse(clone)

    view = _report(lab.request({"one": [clone]}))

    assert view.freshness is not None
    assert _rows(view)["alpha"].reason == reason
    expected = "partial" if reason == "timed out" else "offline"
    assert view.freshness.status == expected


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        ("ssh: Could not resolve hostname github.com", "unreachable"),
        ("ssh: connect to host h port 22: Connection timed out", "unreachable"),
        (
            "git@github.com: Permission denied (publickey).\n"
            "Please make sure you have the correct access rights",
            "access denied",
        ),
        ("ERROR: Repository not found.", "access denied"),
        ("fatal: terminal prompts disabled", "access denied"),
        ("fatal: something nobody has seen", "check failed"),
    ],
)
def test_failures_become_short_reasons(stderr: str, reason: str) -> None:
    assert refresh._failure_reason(stderr) == reason


def test_raw_git_output_never_reaches_the_report(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = lab.clone("alpha")
    lab.refuse(clone, "Permission denied for secret-token")

    assert _stats(monkeypatch, lab.request({"one": [clone]})) == 0

    captured = capsys.readouterr()
    assert "access denied" in captured.out
    assert "secret-token" not in captured.out + captured.err


def test_a_fetch_changes_nothing_but_the_tracking_branch(lab: _Lab) -> None:
    clone = lab.clone("alpha")
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "branch", "local-work")
    (clone / "staged.txt").write_text("staged")
    _git(clone, "add", "staged.txt")
    (clone / "staged.txt").write_text("dirty")
    (clone / "untracked.txt").write_text("untracked")

    def state() -> dict[str, object]:
        fetch_head = clone / ".git" / "FETCH_HEAD"
        return {
            "head": (clone / ".git" / "HEAD").read_text(),
            "branches": _git(clone, "for-each-ref", "refs/heads", "refs/tags"),
            "index": (clone / ".git" / "index").read_bytes(),
            "files": {p.name: p.read_text() for p in clone.glob("*.txt")},
            "fetch_head": (fetch_head.read_bytes(), fetch_head.stat().st_mtime_ns),
        }

    before = state()
    tip = lab.push("alpha", tag="v1")
    for mode in ("check", "fetch"):
        assert _commits(_report(lab.request({"alpha": [clone]}), mode)) == [2]

    assert state() == before
    assert _git(clone, "rev-parse", "origin/main") == tip


def test_no_fetch_and_the_tui_run_no_origin_command(
    lab: _Lab,
    spy: _GitSpy,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clone = lab.clone("alpha")
    lab.push("alpha")
    request = lab.request({"one": [clone]})

    assert _stats(monkeypatch, request, "-N") == 0
    out = capsys.readouterr().out
    assert "Not checked (-N) · counts come from local copies" in out
    assert "1 commits" in out
    assert "≥" not in out
    assert " · check " not in out

    monkeypatch.setattr(
        project_loader, "build_project_stats_request", lambda *a, **k: request
    )
    result = load_statistics_view("projects", _RANGE)
    assert result.project_stats is not None
    assert result.project_stats.freshness is None
    assert _commits(result.project_stats) == [1]
    assert spy.calls == []


def test_json_is_one_object_whose_data_matches_the_tui(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = lab.clone("alpha")
    request = lab.request({"one": [clone]})

    assert _stats(monkeypatch, request, "-j") == 0
    envelope = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        project_loader, "build_project_stats_request", lambda *a, **k: request
    )
    tui = load_statistics_view("projects", _RANGE).project_stats
    assert tui is not None

    def counts(data: dict[str, Any]) -> list[Any]:
        return [
            (project["key"], project["output"], repo["output"], repo["ref"]["commit"])
            for project in data["projects"]
            for repo in project["repos"]
        ]

    assert counts(envelope["data"]) == counts(tui.data)
    assert envelope["data"].keys() == tui.data.keys()
    assert envelope["freshness"]["status"] == "confirmed"
    assert type(envelope["data"]["projects"][0]["output"]["commits"]) is int


@pytest.mark.parametrize("branch", ["release/2.x", "c++"])
def test_unusual_branch_names_still_produce_a_count(lab: _Lab, branch: str) -> None:
    clone = lab.clone("alpha", branch=branch)
    lab.push("alpha")

    view = _report(lab.request({"one": [clone]}))

    assert _commits(view) == [2]
    row = _rows(view)["alpha"]
    assert (row.branch, row.status) == (branch, "updated")


def test_projects_sharing_a_clone_check_it_once(lab: _Lab, spy: _GitSpy) -> None:
    clone = lab.clone("shared")

    view = _report(lab.request({"one": [clone], "two": [clone]}))

    assert [call[0] for call in spy.calls].count("ls-remote") == 1
    assert view.freshness is not None
    assert len(view.freshness.repos) == 1
    assert view.freshness.repos[0].projects == ("one", "two")


def test_confirmed_check_dates_the_next_no_fetch_run(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = lab.clone("alpha")
    _git(clone, "fetch", "-q", "origin")
    stale = time.time() - 9 * 3600
    os.utime(clone / ".git" / "FETCH_HEAD", (stale, stale))
    request = lab.request({"one": [clone]})

    assert _stats(monkeypatch, request, "-N") == 0
    assert "last checked 9 h ago" in capsys.readouterr().out
    assert _stats(monkeypatch, request) == 0
    capsys.readouterr()
    assert _stats(monkeypatch, request, "-N") == 0
    assert "last checked just now" in capsys.readouterr().out

    checks = _load(request).repo_checks
    assert [check.repo_id for check in checks] == ["primary:alpha"]
    assert checks[0].checked_at > stale + 8 * 3600


def test_failed_check_keeps_the_old_date(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clone, good = lab.clone("alpha"), lab.clone("good")
    _git(clone, "fetch", "-q", "origin")
    stale = time.time() - 9 * 3600
    os.utime(clone / ".git" / "FETCH_HEAD", (stale, stale))
    lab.refuse(clone)

    request = lab.request({"one": [clone, good]})
    assert _stats(monkeypatch, request, "-f", "markdown") == 0

    line = "alpha not checked (unreachable) · last checked 9 h ago"
    assert line in capsys.readouterr().out


def test_repo_without_origin_is_plain(lab: _Lab) -> None:
    alone, tracked = lab.clone("alone"), lab.clone("tracked")
    _git(alone, "remote", "remove", "origin")

    view = _report(lab.request({"one": [alone, tracked]}))

    assert view.freshness is not None
    assert view.freshness.status == "confirmed"
    assert _rows(view)["alone"].status == "no_origin"
    assert not view.commits_unconfirmed


def test_hidden_projects_are_checked_but_never_listed(lab: _Lab, spy: _GitSpy) -> None:
    shown, hidden = lab.clone("shown"), lab.clone("hidden")
    request = lab.request({"one": [shown], "off": [hidden]})
    request.data["projects"][1].update(state="disabled", selection="if_runs")

    view = _report(request)

    assert [call[0] for call in spy.calls].count("ls-remote") == 2
    assert [project.key for project in view.projects] == ["one"]
    assert list(_rows(view)) == ["shown"]


def test_missing_clone_is_left_to_the_not_cloned_issue(lab: _Lab) -> None:
    result = refresh.refresh_project_repos(
        lab.request({"one": [lab.root / "gone"]}), "check"
    )

    assert result.clones == ()


def test_empty_origin_has_no_default_branch(lab: _Lab) -> None:
    clone = lab.clone("alpha")
    empty = lab.root / "empty.git"
    empty.mkdir()
    _git(empty, "init", "-q", "--bare")
    _git(clone, "remote", "set-url", "origin", str(empty))

    row = _rows(_report(lab.request({"one": [clone]})))["alpha"]

    assert (row.status, row.reason) == ("unconfirmed", "no default branch")


def test_default_branch_parsing_rejects_refspec_characters() -> None:
    commit = "a" * 40
    listing = f"ref: refs/heads/*\tHEAD\n{commit}\tHEAD\n{'b' * 40}\trefs/x/HEAD\n"

    assert refresh._parse_answer(listing) == (None, commit)


def test_git_environment_is_scrubbed_and_untranslated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")

    env = refresh._git_env()

    assert "GIT_DIR" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["LC_ALL"] == "C"
