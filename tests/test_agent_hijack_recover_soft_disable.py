"""Soft provider disables remain usable for hijack recovery targets."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.hijack import _recover_prepare, _recovery_admission_dispatcher
from sase.agent.hijack.recover_common import RecoveryRefusal
from sase.llm_provider.provider_disable import TemporaryProviderDisable
from tests._agent_hijack_recover_helpers import record as make_record, write_done


def _record(tmp_path: Path) -> dict[str, Any]:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "raw_prompt.md").write_text("Finish the task.\n", encoding="utf-8")
    (artifacts / "chat.md").write_text("Partial work.\n", encoding="utf-8")
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": "acme--3", "chat_path": str(artifacts / "chat.md")}),
        encoding="utf-8",
    )
    write_done(artifacts / "done.json")
    return make_record(artifacts, model_alias="large", model_alias_trail=["large"])


def _disable(mode: str) -> TemporaryProviderDisable:
    return TemporaryProviderDisable(
        version=2,
        provider="claude",
        created_at=1.0,
        expires_at=None,
        source="test",
        mode=mode,
    )


def _patch_disables(
    monkeypatch: pytest.MonkeyPatch,
    disable: TemporaryProviderDisable,
    *,
    available: bool = True,
) -> list[dict[str, Any]]:
    from sase.llm_provider import model_alias_resolution_types, provider_disable_peek

    calls: list[dict[str, Any]] = []

    def is_available(target: str, *, provider_disables: dict[str, Any]) -> bool:
        calls.append({"target": target, "provider_disables": provider_disables})
        return available

    monkeypatch.setattr(
        provider_disable_peek,
        "peek_active_provider_disables",
        lambda: {"claude": disable},
    )
    monkeypatch.setattr(
        model_alias_resolution_types,
        "resolved_target_is_available",
        is_available,
    )
    return calls


def test_execution_facts_allow_soft_disable_and_preserve_routing_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soft = _disable("soft")
    calls = _patch_disables(monkeypatch, soft)

    facts = _recover_prepare._default_execution_facts(
        _record(tmp_path), "claude/opus@xhigh", "prepare"
    )

    assert facts["provider_disabled"] is False
    assert facts["pinned_available"] is True
    assert facts["pinned_unavailable_reason"] is None
    assert facts["current_target"] == "claude/opus@xhigh"
    assert calls == [{"target": "claude/opus", "provider_disables": {"claude": soft}}]


def test_execution_facts_refuse_hard_disable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_disables(monkeypatch, _disable("hard"))

    facts = _recover_prepare._default_execution_facts(
        _record(tmp_path), "claude/opus@xhigh", "prepare"
    )

    assert facts["provider_disabled"] is True
    assert facts["pinned_available"] is False
    assert "hard-disabled" in str(facts["pinned_unavailable_reason"])
    assert facts["model_unavailable"] is False
    assert calls == []


@pytest.mark.parametrize(
    ("mode", "expected_exception"),
    [("soft", None), ("hard", RecoveryRefusal)],
)
def test_real_validator_allows_soft_but_rejects_hard_disable(
    mode: str,
    expected_exception: type[Exception] | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_disables(monkeypatch, _disable(mode))
    record = _record(tmp_path)
    target = SimpleNamespace(concrete_target="claude/opus@xhigh", action="escalate")

    if expected_exception is None:
        _recover_prepare.validate_pinned_target(
            record, target, mode="prepare", seams=SimpleNamespace(execution_facts=None)
        )
    else:
        with pytest.raises(expected_exception) as exc_info:
            _recover_prepare.validate_pinned_target(
                record,
                target,
                mode="prepare",
                seams=SimpleNamespace(execution_facts=None),
            )
        assert isinstance(exc_info.value, RecoveryRefusal)
        assert exc_info.value.code == "provider_disabled"


@pytest.mark.parametrize(
    ("mode", "available", "expected"),
    [
        ("soft", True, (True, None)),
        ("hard", True, (False, "provider 'claude' is hard-disabled")),
        (
            "soft",
            False,
            (False, "provider/model claude/opus is unavailable"),
        ),
    ],
)
def test_target_available_checks_hardness_and_routing(
    mode: str,
    available: bool,
    expected: tuple[bool, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_disables(monkeypatch, _disable(mode), available=available)

    assert (
        _recovery_admission_dispatcher._target_available("claude/opus@xhigh")
        == expected
    )
    assert (bool(calls)) is (mode == "soft")
