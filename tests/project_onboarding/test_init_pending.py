"""Onboarding init_pending regression tests (sase-1w1.5)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sase.project_onboarding.journal import (
    is_init_pending_for_project,
    lookup_journal,
)

from tests.project_onboarding._apply_test_support import (
    IDENTITY,
    KEY,
    FakeGh,
    fake_gh,  # noqa: F811
    request as make_request,
    run,
)


def _create_request(checkout: str, **overrides: Any) -> dict[str, Any]:
    payload = make_request(
        checkout,
        mode="create",
        creation={"visibility": "private", "summary": []},
        options={"visibility": "private"},
    )
    payload["requested"] = {"setup": "auto", "make_current": False}
    payload.update(overrides)
    return payload


class TestInitPendingCreate:
    def test_non_tty_create_with_init_pending_records_flag(
        self,
        fake_gh: FakeGh,  # noqa: F811
        monkeypatch: Any,
    ) -> None:
        fake_gh.probe_status = "not_found"
        monkeypatch.setattr(
            "sase.project_onboarding._apply_run.detect_actor", lambda **_k: "human"
        )
        result, _ = run(_create_request(fake_gh.checkouts[IDENTITY]))

        assert result["status"] == "ok"
        assert result["next_argv"] == ["sase", "init", "-p", KEY]
        assert result["init_pending"] is True
        message = str(result["message"])
        assert "enabled and managed" in message
        assert "no sidecar repos" in message
        assert "retention" in message
        assert "bead cleanup" in message
        assert "issue mirroring" in message
        assert "sase init -p" in message
        assert "terminal" in message

        journal = lookup_journal(IDENTITY)
        assert journal is not None
        assert journal["status"] == "complete"
        assert journal.get("init_pending") is True
        assert is_init_pending_for_project(KEY) is True

    def test_tty_create_that_runs_init_does_not_set_flag(
        self, monkeypatch: Any
    ) -> None:
        from sase.main import project_handler_add as add_cli

        raw = {
            "event": "result",
            "status": "ok",
            "project": {"key": KEY, "name": "bob"},
            "next_argv": ["sase", "init", "-p", KEY],
            "message": "bob is enabled and managed but has no sidecar repos yet",
            "init_pending": True,
        }
        monkeypatch.setattr("builtins.input", lambda _prompt: "")
        monkeypatch.setattr(
            add_cli.subprocess, "run", lambda argv, check: SimpleNamespace(returncode=0)
        )
        updated = add_cli._offer_init(dict(raw))
        assert updated["status"] == "ok"
        assert updated["next_argv"] == []
        assert updated["init_pending"] is False


class TestInitPendingShow:
    def test_project_show_renders_init_pending(
        self,
        fake_gh: FakeGh,  # noqa: F811
        monkeypatch: Any,
        capsys: Any,
    ) -> None:
        fake_gh.probe_status = "not_found"
        monkeypatch.setattr(
            "sase.project_onboarding._apply_run.detect_actor", lambda **_k: "human"
        )
        result, _ = run(_create_request(fake_gh.checkouts[IDENTITY]))
        assert result["init_pending"] is True

        from sase.core.project_lifecycle_wire import (
            PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
            ProjectRecordWire,
        )
        from sase.main.project_handler_render import (
            print_record_detail,
            record_to_json_dict,
        )
        from sase.project_onboarding.init_pending import is_project_init_pending

        record = ProjectRecordWire(
            schema_version=PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
            project_name=KEY,
            project_dir=f"/tmp/projects/{KEY}",
            project_file=f"/tmp/projects/{KEY}/{KEY}.sase",
            archive_file=None,
            workspace_dir=fake_gh.checkouts[IDENTITY],
            state="enabled",
            state_explicit=False,
            system_managed=False,
            active_claim_count=0,
            launchable=True,
            aliases=[],
            warnings=[],
            parse_warnings=[],
            display_name=None,
            is_project=True,
            vcs_kind="gh",
        )
        assert is_project_init_pending(KEY, fake_gh.checkouts[IDENTITY]) is True

        payload = record_to_json_dict(record, init_pending=True)
        assert payload["init_pending"] is True
        assert payload["next_argv"] == ["sase", "init", "-p", KEY]

        print_record_detail(record, init_pending=True)
        out = capsys.readouterr().out
        assert "Init: pending" in out
        assert "no sidecar repos" in out
        assert f"sase init -p {KEY}" in out
        assert "terminal" in out

    def test_missing_store_on_managed_project_is_pending(self, tmp_path: Path) -> None:
        from sase.project_onboarding.init_pending import is_project_init_pending

        checkout = tmp_path / "primary"
        (checkout / "sase").mkdir(parents=True)
        (checkout / "sase" / "sase.yml").write_text(
            "is_sase_managed: true\n", encoding="utf-8"
        )
        assert is_project_init_pending("no-such-project-xyz", str(checkout)) is True

    def test_skill_source_mentions_init_pending(self) -> None:
        from pathlib import Path as _Path

        source = _Path("src/sase/macros/skills/sase_project.md").read_text(
            encoding="utf-8"
        )
        assert "init_pending: true" in source
        assert "sase init -p" in source
        assert "do not mark the onboarding done" in source
