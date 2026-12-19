"""Tests for the retired xprompt authored-surface doctor check."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.doctor import checks_config
from sase.doctor.checks_config_retired import (
    RETIRED_ACE_SNIPPETS_CHECK_ID,
    RETIRED_XPROMPT_NAMES_CHECK_ID,
    check_config_retired_ace_snippets,
    check_config_retired_xprompt_names,
)
from sase.doctor.runner import DoctorContext, default_doctor_context


def _doctor_context(tmp_path: Path, env: dict[str, str] | None = None) -> DoctorContext:
    return DoctorContext(cwd=tmp_path, project=None, sase_home=tmp_path, env=env or {})


def test_retired_names_check_is_registered() -> None:
    specs = checks_config.config_check_specs(default_doctor_context())
    spec_by_id = {spec.id: spec for spec in specs}

    assert RETIRED_XPROMPT_NAMES_CHECK_ID in spec_by_id
    assert spec_by_id[RETIRED_XPROMPT_NAMES_CHECK_ID].group == "config"


def test_retired_names_reports_env_without_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.config.core.load_config_layers", lambda: [])
    monkeypatch.setattr(
        "sase.content_layout.resolve_macro_file_sources", lambda **_k: ()
    )

    check = check_config_retired_xprompt_names(
        _doctor_context(tmp_path, env={"SASE_XPROMPT_LSP_CMD": "secret-cmd"})
    )

    assert check.id == "config.retired_xprompt_names"
    assert check.status == "WARN"
    assert any(
        finding["surface"] == "$SASE_XPROMPT_LSP_CMD is set"
        for finding in check.data["findings"]
    )
    assert "secret-cmd" not in str(check.details)
    assert "secret-cmd" not in str(check.data)


def test_retired_names_ok_on_clean_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.metadata as importlib_metadata

    monkeypatch.setattr("sase.config.core.load_config_layers", lambda: [])
    monkeypatch.setattr(
        "sase.content_layout.resolve_macro_file_sources", lambda **_k: ()
    )
    monkeypatch.setattr(importlib_metadata, "entry_points", lambda: ())

    check = check_config_retired_xprompt_names(_doctor_context(tmp_path))

    assert check.status == "OK"
    assert list(check.data["findings"]) == []


def test_retired_ace_snippets_check_is_registered() -> None:
    specs = checks_config.config_check_specs(default_doctor_context())
    spec_by_id = {spec.id: spec for spec in specs}

    assert RETIRED_ACE_SNIPPETS_CHECK_ID in spec_by_id
    assert spec_by_id[RETIRED_ACE_SNIPPETS_CHECK_ID].group == "config"


def test_retired_ace_snippets_warns_with_migrate_when_snippets_yml_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "sase.config.core.load_config_layers",
        lambda: [
            SimpleNamespace(
                name="user",
                path=str(tmp_path / "sase.yml"),
                data={"ace": {"snippets": {"todo": "x"}, "snippet_config_path": ""}},
            )
        ],
    )
    missing_snipstop = tmp_path / "snipstop" / "snippets.yml"

    check = check_config_retired_ace_snippets(
        _doctor_context(tmp_path, env={"SNIPSTOP_CONFIG": str(missing_snipstop)})
    )

    assert check.id == RETIRED_ACE_SNIPPETS_CHECK_ID
    assert check.status == "WARN"
    assert "snipstop migrate --from-sase --add-em-dash" in "\n".join(check.next_steps)
    assert check.data["snipstop_config_exists"] is False
    assert check.data["count"] == 1
    assert "no longer loaded" in check.summary


def test_retired_ace_snippets_warns_ignored_when_snippets_yml_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "sase.config.core.load_config_layers",
        lambda: [
            SimpleNamespace(
                name="user",
                path=str(tmp_path / "sase.yml"),
                data={"ace": {"snippets": {"todo": "x"}}},
            )
        ],
    )
    existing_snipstop = tmp_path / "snipstop" / "snippets.yml"
    existing_snipstop.parent.mkdir(parents=True)
    existing_snipstop.write_text("snippets:\n  todo: x\n", encoding="utf-8")

    check = check_config_retired_ace_snippets(
        _doctor_context(tmp_path, env={"SNIPSTOP_CONFIG": str(existing_snipstop)})
    )

    assert check.status == "WARN"
    assert "authoritative" in check.summary
    assert check.data["snipstop_config_exists"] is True
    assert check.data["count"] == 1


@pytest.mark.parametrize("path", ["", "  ", None, "old.yml"])
def test_retired_ace_snippets_only_reports_nonempty_authored_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str | None
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "sase.config.core.load_config_layers",
        lambda: [
            SimpleNamespace(name="default", data={"ace": {"snippets": {"todo": "x"}}}),
            SimpleNamespace(
                name="user", data={"ace": {"snippets": {}, "snippet_config_path": path}}
            ),
        ],
    )
    check = check_config_retired_ace_snippets(_doctor_context(tmp_path))
    assert check.status == ("WARN" if path == "old.yml" else "OK")
    assert check.data["count"] == int(path == "old.yml")


def test_retired_ace_snippets_ok_when_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "sase.config.core.load_config_layers",
        lambda: [
            SimpleNamespace(
                name="user",
                path=str(tmp_path / "sase.yml"),
                data={"ace": {"page_size": 100}},
            )
        ],
    )

    check = check_config_retired_ace_snippets(_doctor_context(tmp_path))

    assert check.status == "OK"
    assert check.data["count"] == 0
