"""``sase artifact link adopt-project`` against real clones and remotes."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path

import pytest

from sase.artifact_cli.link_adopt import handle_link_adopt_project
from sase.core.paths import sase_projects_dir
from sase.linked_repos import hidden_sidecar_clone_dir
from sase.main.parser import create_parser
import sase.sdd._artifact_link_adopt_apply as adopt_apply
from sase.sdd._artifact_link_adopt_plan import ArtifactLinkAdoptError
from sase.sdd._artifact_link_event_local_store import artifact_link_local_event_root
from sase.sdd._artifact_link_outbox_parked import (
    append_artifact_link_parked_entries,
    parked_entry_from_outbox,
)
from sase.sdd._artifact_link_project_identity import local_adoption_path
from sase.sdd.artifact_link_outbox import read_artifact_link_outbox_entries
from sase.sdd.store import write_sdd_store_record
from tests._conftest_environment import redirect_sase_home
from tests.sdd._artifact_link_event_store_test_helpers import write_event
from tests.sdd._artifact_link_rename_helpers import (
    CURRENT,
    FORMER,
    THIRD,
    put_event,
    queue_event,
    record_bytes,
    register_project,
    seeded_remotes,
    write_local_event,
    write_record,
)
from tests.sdd_store._helpers import clone, commit_all, git

RECORD = "link-events/PROJECT.json"


class Fleet:
    """Shared remotes, and one SASE home and checkout per machine."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.remotes = seeded_remotes(
            tmp_path,
            {
                "plans": [put_event("a" * 32)],
                "research": [put_event("b" * 32, source="research:202608/r.md")],
            },
        )

    def use(self, machine: str) -> None:
        """Become *machine*: its home, project registry, clones and checkout."""

        base = self.tmp_path / machine
        redirect_sase_home(self.monkeypatch, base / ".sase")
        workspace = base / "ws"
        if not workspace.exists():
            register_project(CURRENT, "enabled", workspace)
            register_project(FORMER, "disabled", base / "old-ws")
            write_sdd_store_record(
                workspace,
                {
                    "schema_version": 3,
                    "storage": "sidecar_repos",
                    "provider": "github",
                    "sidecars": {
                        role: {
                            "repo": f"owner/new--{role}",
                            "remote_url": str(remote),
                        }
                        for role, remote in self.remotes.items()
                    },
                },
            )
            for role, remote in self.remotes.items():
                clone(remote, self.root(role))
        self.monkeypatch.chdir(workspace)
        self.monkeypatch.setattr(
            "sase.artifact_cli.link_adopt.resolve_artifact_link_project_key",
            lambda _cwd: CURRENT,
        )
        self.monkeypatch.setattr(
            "sase.bead.workspace.resolve_primary_workspace_for_project",
            lambda key: workspace if key == CURRENT else None,
        )

    @staticmethod
    def root(role: str) -> Path:
        return Path(hidden_sidecar_clone_dir(CURRENT, role))

    def tip(self, role: str) -> str:
        return git(["rev-parse", "main"], self.remotes[role]).stdout.strip()

    def tips(self) -> list[str]:
        return [self.tip(role) for role in self.remotes]

    def published(self, role: str) -> bool:
        listed = git(["ls-tree", "-r", "--name-only", "main"], self.remotes[role])
        return RECORD in listed.stdout.splitlines()

    def push_from_peer(self, role: str, change: Callable[[Path], object]) -> str:
        peer = self.tmp_path / "peers" / f"{role}-{self.tip(role)[:8]}"
        clone(self.remotes[role], peer)
        change(peer)
        commit_all(peer, "peer change")
        git(["push"], peer)
        return self.tip(role)


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    fleet = Fleet(tmp_path, monkeypatch)
    fleet.use("apollo")
    return fleet


Run = Callable[..., tuple[int, dict[str, object], str]]


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Run:
    def _run(
        token: str | None = None, former: str = FORMER
    ) -> tuple[int, dict[str, object], str]:
        capsys.readouterr()
        code = handle_link_adopt_project(
            argparse.Namespace(former_key=former, apply=token, json=True)
        )
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else {}, captured.err

    return _run


def _token(run: Run) -> str:
    code, payload, error = run()
    assert code == 0, error
    return str(payload["token"])


def _files(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


def test_parser_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    parser = create_parser()
    args = parser.parse_args(
        ["artifact", "link", "adopt-project", FORMER, "-a", "adopt-1", "-j"]
    )
    assert (args.former_key, args.apply, args.json) == (FORMER, "adopt-1", True)
    with pytest.raises(SystemExit):
        parser.parse_args(["artifact", "link", "adopt-project", "--help"])
    shown = capsys.readouterr().out
    assert "FORMER_KEY" in shown and "writes nothing" in shown


def test_preview_reports_state_and_writes_nothing(
    fleet: Fleet, run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    write_local_event(
        put_event("c" * 32, source="agent:x", relation="related", target="agent:y")
    )
    queue_event(put_event("d" * 32))
    for lock in sase_projects_dir().rglob("*.lock"):
        lock.unlink()
    before = _files(fleet.tmp_path)

    code, payload, _error = run()

    assert code == 0
    assert payload["applied"] is payload["complete"] is False
    assert payload["former_local"] == {
        "local_events": 1,
        "parked_events": 0,
        "queued_events": 1,
    }
    roles = {role["role"]: role for role in payload["roles"]}  # type: ignore[index,attr-defined]
    assert roles["plans"]["event_counts"] == {FORMER: 1}
    assert roles["plans"]["head"] == fleet.tip("plans")
    assert len(roles["research"]["events_tree"]) == 40
    assert run()[1]["token"] == payload["token"]
    handle_link_adopt_project(
        argparse.Namespace(former_key=FORMER, apply=None, json=False)
    )
    shown = capsys.readouterr().out
    assert f"key {CURRENT}" in shown
    assert f"adopt-project {FORMER} --apply {payload['token']}" in shown
    assert _files(fleet.tmp_path) == before


def test_apply_commits_once_per_sidecar_then_only_confirms_elsewhere(
    fleet: Fleet, run: Run
) -> None:
    bases = {role: fleet.tip(role) for role in fleet.remotes}
    trees = {
        role: git(["rev-parse", "main:link-events/v1"], remote).stdout
        for role, remote in fleet.remotes.items()
    }

    code, payload, error = run(_token(run))

    assert code == 0, error
    assert payload["applied"] is payload["local_confirmation_written"] is True
    assert len(payload["published"]) == 2  # type: ignore[arg-type]
    for role, remote in fleet.remotes.items():
        span = f"{bases[role]}..main"
        assert git(["rev-list", "--count", span], remote).stdout.strip() == "1"
        changed = git(["diff", "--name-only", bases[role], "main"], remote).stdout
        assert changed.splitlines() == [RECORD]
        shown = git(["show", f"main:{RECORD}"], remote).stdout
        assert shown.encode() == record_bytes()
        assert git(["rev-parse", "main:link-events/v1"], remote).stdout == trees[role]
        assert git(["status", "--porcelain"], fleet.root(role)).stdout == ""
    assert local_adoption_path(CURRENT).read_bytes() == record_bytes()
    assert run()[1]["complete"] is True

    tips = fleet.tips()
    fleet.use("athena")
    assert not local_adoption_path(CURRENT).exists()
    code, payload, error = run(_token(run))
    assert code == 0, error
    assert payload["published"] == []
    assert payload["local_confirmation_written"] is True
    assert fleet.tips() == tips


def test_restart_after_one_push_publishes_only_the_missing_record(
    fleet: Fleet, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = adopt_apply._publish_record

    def _fail_second(store: object, role: object) -> object:
        if fleet.published("plans"):
            raise ArtifactLinkAdoptError("interrupted")
        return real(store, role)  # type: ignore[arg-type]

    monkeypatch.setattr(adopt_apply, "_publish_record", _fail_second)
    code, _payload, error = run(_token(run))
    assert (code, "interrupted" in error) == (1, True)
    assert not local_adoption_path(CURRENT).exists()
    monkeypatch.setattr(adopt_apply, "_publish_record", real)
    plans_tip = fleet.tip("plans")

    code, payload, error = run(_token(run))

    assert code == 0, error
    assert [item["role"] for item in payload["published"]] == ["research"]  # type: ignore[attr-defined]
    assert fleet.tip("plans") == plans_tip


@pytest.mark.parametrize("equivalent", [True, False])
def test_racing_writer(
    fleet: Fleet, run: Run, monkeypatch: pytest.MonkeyPatch, equivalent: bool
) -> None:
    """A peer that lands first is accepted only if it published the same record."""

    token = _token(run)
    real = adopt_apply._commit_record

    def _commit_then_race(store: object, role: object) -> str:
        sha = real(store, role)  # type: ignore[arg-type]
        if role.sidecar.role == "plans":  # type: ignore[attr-defined]
            fleet.push_from_peer(
                "plans",
                write_record
                if equivalent
                else lambda peer: write_event(peer, put_event("e" * 32)),
            )
        return sha

    monkeypatch.setattr(adopt_apply, "_commit_record", _commit_then_race)
    code, payload, error = run(token)

    head = git(["rev-parse", "HEAD"], fleet.root("plans")).stdout.strip()
    assert git(["status", "--porcelain"], fleet.root("plans")).stdout == ""
    if equivalent:
        assert code == 0, error
        assert payload["published"][0]["by_peer"] is True  # type: ignore[index]
        assert head == fleet.tip("plans")
    else:
        assert code == 1
        assert "not published" in error
        assert not fleet.published("plans")
        assert not fleet.published("research")
        assert not local_adoption_path(CURRENT).exists()


def test_uncertain_push_is_settled_by_the_fetch(
    fleet: Fleet, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _token(run)
    real = adopt_apply._git

    def _push_then_fail(root: Path, *args: str) -> None:
        real(root, *args)
        if args[0] == "push":
            raise ArtifactLinkAdoptError("timed out")

    monkeypatch.setattr(adopt_apply, "_git", _push_then_fail)
    code, payload, error = run(token)

    assert code == 0, error
    assert [item["by_peer"] for item in payload["published"]] == [False, False]  # type: ignore[attr-defined]


def test_stale_token_is_refused_before_any_write(fleet: Fleet, run: Run) -> None:
    token = _token(run)
    fleet.push_from_peer("research", lambda p: write_event(p, put_event("e" * 32)))
    tips = fleet.tips()

    code, _payload, error = run(token)

    assert code == 1
    assert "preview again" in error
    assert fleet.tips() == tips
    assert not (fleet.root("plans") / RECORD).exists()


def test_extra_changes_in_the_commit_are_refused_and_undone(
    fleet: Fleet, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = adopt_apply.commit_artifact_link_indexes

    def _commit_more(paths: object, **kwargs: object) -> object:
        [(root, extra)] = kwargs["extra_paths_by_root"].items()  # type: ignore[attr-defined]
        (root / "README.md").write_text("changed\n", encoding="utf-8")
        extra.append(root / "README.md")
        return real(paths, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(adopt_apply, "commit_artifact_link_indexes", _commit_more)
    tips = fleet.tips()
    code, _payload, error = run(_token(run))

    assert code == 1
    assert "other files: " in error
    assert fleet.tips() == tips
    root = fleet.root("plans")
    assert git(["status", "--porcelain"], root).stdout == ""
    assert git(["rev-parse", "HEAD"], root).stdout.strip() == tips[0]


def _dirty(fleet: Fleet) -> None:
    (fleet.root("plans") / "README.md").write_text("mine\n", encoding="utf-8")


def _ahead(fleet: Fleet) -> None:
    _dirty(fleet)
    commit_all(fleet.root("plans"), "local only")


def _wrong_push_url(fleet: Fleet) -> None:
    git(
        ["remote", "set-url", "--push", "origin", str(fleet.remotes["research"])],
        fleet.root("plans"),
    )


def _missing_clone(fleet: Fleet) -> None:
    fleet.root("research").rename(fleet.tmp_path / "gone")


def _enabled_source(fleet: Fleet) -> None:
    register_project(FORMER, "enabled", fleet.tmp_path / "old")


def _unregistered_source(fleet: Fleet) -> None:
    (sase_projects_dir() / FORMER).rename(fleet.tmp_path / "unregistered")


def _unrelated_key(fleet: Fleet) -> None:
    root = fleet.root("plans")
    write_event(root, put_event("e" * 32, THIRD))
    commit_all(root, "third")
    git(["push"], root)


def _foreign_record(fleet: Fleet) -> None:
    root = fleet.root("plans")
    write_record(root, record_bytes(FORMER, THIRD))
    commit_all(root, "foreign")
    git(["push"], root)


def _reused_id(fleet: Fleet) -> None:
    queue_event(put_event("a" * 32, CURRENT))


def _reused_parked_id(fleet: Fleet) -> None:
    queue_event(put_event("a" * 32, CURRENT))
    [entry] = read_artifact_link_outbox_entries(CURRENT)
    append_artifact_link_parked_entries(
        CURRENT, [parked_entry_from_outbox(entry, reasons=("absent",))]
    )
    (sase_projects_dir() / CURRENT / "artifact-link-outbox.jsonl").unlink()


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (_dirty, "uncommitted changes"),
        (_ahead, "not published"),
        (_wrong_push_url, "configured remote"),
        (_missing_clone, "no machine clone"),
        (_enabled_source, "is enabled"),
        (_unregistered_source, "not a registered project"),
        (_unrelated_key, THIRD),
        (_foreign_record, THIRD),
        (_reused_id, "more than one project key"),
        (_reused_parked_id, "more than one project key"),
    ],
)
def test_preview_refuses_an_unsafe_store(
    fleet: Fleet, run: Run, break_it: Callable[[Fleet], None], message: str
) -> None:
    break_it(fleet)
    tips = fleet.tips()

    code, payload, error = run()

    assert (code, payload) == (1, {})
    assert message in error
    assert run("adopt-anything")[0] == 1
    assert fleet.tips() == tips
    assert not local_adoption_path(CURRENT).exists()


def test_a_key_without_shared_evidence_is_refused_without_reading_it(
    fleet: Fleet, run: Run
) -> None:
    register_project(THIRD, "disabled", fleet.tmp_path / "third")
    write_event(artifact_link_local_event_root(THIRD), put_event("f" * 32, THIRD))

    code, _payload, error = run(former=THIRD)

    assert code == 1
    assert "nothing shows" in error or FORMER in error
