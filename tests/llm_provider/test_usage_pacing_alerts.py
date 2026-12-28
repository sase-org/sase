"""Reserve notices and doctor inspect the same weekly facts as alias routing."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from sase.doctor import checks_providers_pacing as doctor
from sase.llm_provider import config, load_balancing, registry
from sase.llm_provider.provider_disable import TemporaryProviderDisable
from sase.llm_provider.provider_priority import (
    TemporaryProviderPriority,
    provider_routing_context_from_parts,
)
from sase.llm_provider.temporary_override_state import TemporaryLLMOverride
from sase.llm_provider.usage import pacing, pacing_alerts, refresh_runner
from sase.llm_provider.usage.types import UsageProbeResult
from sase.notifications.store import load_notifications, mark_dismissed
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import (
    NOW,
    READINGS,
    usage_observations,
    usage_read,
)


def _unexpected(*args, **kwargs):
    pytest.fail("unexpected store, override or pool access")


@pytest.fixture(autouse=True)
def _offline(monkeypatch, real_model_alias_defaults):
    mock_provider_config(monkeypatch, {"pacing": {"enabled": True}})
    monkeypatch.delenv("SASE_MODEL_ALIAS_OVERRIDES", raising=False)
    monkeypatch.setattr(registry, "registered_provider_names", lambda: list(READINGS))
    monkeypatch.setattr(config, "_active_alias_overrides", _unexpected)
    monkeypatch.setattr(load_balancing, "_locked_state", _unexpected)
    monkeypatch.setattr(pacing, "peek_active_alias_overrides", lambda now: {})
    monkeypatch.setattr(
        pacing,
        "peek_provider_routing_context",
        lambda now: provider_routing_context_from_parts({}, None, captured_at=now),
    )
    monkeypatch.setattr(
        pacing,
        "provider_routing_facts",
        lambda name: {
            "provider": name,
            "registered": True,
            "user_facing": True,
            "cli_available": True,
        },
    )
    yield
    config._get_model_aliases_for_token.cache_clear()


def _refresh(monkeypatch, observations):
    by_provider = {item["provider"]: item for item in observations}
    monkeypatch.setattr(
        refresh_runner,
        "run_usage_probe",
        lambda context, **kwargs: UsageProbeResult(
            observation=by_provider[context.provider]
        ),
    )
    results = refresh_runner.run_admitted_refresh(
        {
            "providers": [
                {"provider": name, "context_id": "test"} for name in by_provider
            ]
        }
    )
    assert len(results) == len(observations)
    for result in results:
        assert result["outcome"] == "ok"
        assert set(result) == {"provider", "outcome", "reason_code", "skipped"}


def test_batch_notifies_at_reserve_once_per_provider_and_reset(monkeypatch):
    now = time.time() - 30
    # Two providers hit reserve together. Both notices need the third provider's
    # new reading, even if the first probe finished before the others started.
    readings = {**READINGS, "claude": (5, 88), "codex": (0, 88), "grok": (2, 58)}
    observations = usage_observations(readings, now)
    _refresh(monkeypatch, observations)
    notices = load_notifications()
    assert {n.action_data["provider"] for n in notices} == {"claude", "codex"}
    assert len(notices) == 2
    for notice in notices:
        assert notice.sender == "llm.pacing"
        assert "5% weekly reserve" in notice.notes[0]
        assert "@large now routes to agy/" in notice.notes[1]
    mark_dismissed(notices[0].id)
    for item in observations:
        item["ordering_token"] += 1
        item["received_at"] += 1
        item["windows"][0]["observed_at"] += 1
    _refresh(monkeypatch, observations)
    assert len(load_notifications()) == 1
    assert len(load_notifications(include_dismissed=True)) == 2
    assert all(
        n.plus_one_count == 0 for n in load_notifications(include_dismissed=True)
    )

    next_window = usage_observations({"claude": (3, 93)}, now + 2)
    _refresh(monkeypatch, next_window)
    rows = load_notifications(include_dismissed=True)
    assert len({n.dedup_key for n in rows}) == 3


def test_failed_or_stale_writes_never_trigger_alerts(monkeypatch):
    observations = usage_observations({"claude": (5, 88)}, time.time() - 30)
    alert = Mock()
    monkeypatch.setattr(pacing_alerts, "notify_pacing_reserves", alert)
    monkeypatch.setattr(
        refresh_runner,
        "record_provider_usage_observation",
        Mock(side_effect=[OSError("write failed"), Mock(accepted=False)]),
    )
    _refresh(monkeypatch, observations)
    _refresh(monkeypatch, observations)
    alert.assert_not_called()


def test_alert_failure_does_not_fail_refresh_or_consume_window(monkeypatch):
    observations = usage_observations({"claude": (4, 88)}, time.time() - 30)
    with monkeypatch.context() as patch:
        patch.setattr(pacing_alerts, "append_notification", Mock(side_effect=OSError))
        _refresh(patch, observations)
    assert not load_notifications()
    pacing_alerts.notify_pacing_reserves(observations)
    assert len(load_notifications()) == 1


def test_edited_xlarge_pool_and_large_override_concurrent_refresh(monkeypatch):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": True, "reserve_percent": 12},
            "model_aliases": {"builtin": {"xlarge": "grok/top || claude/opus"}},
        },
    )
    monkeypatch.setenv("SASE_MODEL_ALIAS_OVERRIDES", '{"large":"muse/custom"}')
    readings = {"grok": (12, 88), "claude": (13, 88), "muse": (1, 88)}
    monkeypatch.setattr(
        pacing_alerts, "load_provider_usage", lambda: usage_read(readings)
    )
    observations = usage_observations(readings)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(pacing_alerts.notify_pacing_reserves, [observations] * 3))
    (notice,) = load_notifications()
    assert notice.action_data["provider"] == "grok"
    assert "12% weekly reserve" in notice.notes[0]
    assert "muse/custom" in notice.notes[1]


def test_cached_reserve_needs_a_new_weekly_reading(monkeypatch):
    readings = {"claude": (3, 88), "codex": (4, 87)}
    monkeypatch.setattr(
        pacing_alerts, "load_provider_usage", lambda: usage_read(readings)
    )
    partial = usage_observations({"claude": (3, 88)})
    partial[0]["windows"][0]["key"] = "session"
    pacing_alerts.notify_pacing_reserves(partial)
    assert not load_notifications()


def test_only_current_weekly_resets_trigger_notices(monkeypatch):
    readings = dict.fromkeys(("claude", "codex", "agy"), (3, 88))
    read = usage_read(readings)
    observations = usage_observations(readings)
    for row in read.snapshot["providers"]:
        window = row["windows"][0]
        if row["provider"] == "claude":
            window["resets_at"] = None
        elif row["provider"] == "codex":
            window["observed_at"] -= 3601
        else:
            # The serialized reset can differ by a fraction of a microsecond.
            window["resets_at"] += 0.00000025
            row["windows"].append(
                {**window, "key": "session", "duration_seconds": 18000}
            )
    monkeypatch.setattr(pacing_alerts, "load_provider_usage", lambda: read)
    pacing_alerts.notify_pacing_reserves(observations)
    (notice,) = load_notifications()
    assert notice.action_data["provider"] == "agy"


def test_pacing_off_does_not_load_usage_or_notify(monkeypatch):
    mock_provider_config(monkeypatch, {})
    monkeypatch.setattr(pacing_alerts, "load_provider_usage", _unexpected)
    monkeypatch.setattr(doctor, "load_provider_usage", _unexpected)
    pacing_alerts.notify_pacing_reserves(usage_observations({"claude": (1, 88)}))
    assert not load_notifications()
    assert doctor.check_llm_pacing().status == "SKIP"


def test_doctor_validates_even_when_off(monkeypatch):
    mock_provider_config(monkeypatch, {"pacing": {"reserve_percent": 51}})
    check = doctor.check_llm_pacing()
    assert check.status == "ERROR"
    assert "llm_provider.pacing.reserve_percent" in check.summary


def test_doctor_default_preference_uses_written_xlarge_only(monkeypatch):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": True},
            "model_aliases": {"builtin": {"xlarge": "grok/top || claude/opus"}},
        },
    )
    monkeypatch.setattr(
        doctor, "load_provider_usage", lambda: usage_read({"grok": (3, 88)})
    )
    check = doctor.check_llm_pacing()
    assert check.status == "WARN"
    assert list(check.data["missing_readings"]) == ["claude"]
    assert "weekly reading for claude" in check.summary
    monkeypatch.setattr(
        doctor,
        "load_provider_usage",
        lambda: usage_read({"grok": (3, 88), "claude": (83, 88)}),
    )
    assert doctor.check_llm_pacing().status == "OK"


def test_doctor_lists_live_controls_and_blind_preferred_group(monkeypatch):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": True, "prefer": ["claude", ["grok", "muse"]]},
            "usage_metrics": {"providers": {"grok": False}},
            "model_aliases": {"builtin": {"small": "codex/pin"}},
        },
    )
    monkeypatch.setenv("SASE_MODEL_ALIAS_OVERRIDES", '{"medium":"codex/model"}')
    priority = TemporaryProviderPriority(1, "codex", NOW - 10, None, "test")
    context = provider_routing_context_from_parts({}, priority, captured_at=NOW)
    monkeypatch.setattr(pacing, "peek_provider_routing_context", lambda now: context)
    override = TemporaryLLMOverride("claude", "opus", "opus", NOW - 1, None, "test")
    monkeypatch.setattr(
        pacing,
        "peek_active_alias_overrides",
        lambda now: dict.fromkeys(
            ("large", "setting:default_model", "xxlarge"), override
        ),
    )
    read = usage_read({"claude": (83, 88), "muse": (50, 55)})
    read.snapshot["providers"][1]["windows"][0]["observed_at"] -= 3601
    monkeypatch.setattr(doctor, "load_provider_usage", lambda: read)
    check = doctor.check_llm_pacing()
    assert check.status == "WARN"
    assert check.data["provider_priority"] == "codex"
    assert set(check.data["blocked_routes"]) == {
        "@large",
        "@medium",
        "@small",
        "default_model",
    }
    assert set(check.data["missing_readings"]) == {"grok", "muse"}
    assert list(check.data["disabled_providers"]) == ["grok"]
    assert not load_notifications()


def test_doctor_warns_when_collection_is_off_even_with_fresh_data(monkeypatch):
    mock_provider_config(
        monkeypatch, {"pacing": {"enabled": True}, "usage_metrics": {"enabled": False}}
    )
    monkeypatch.setattr(doctor, "load_provider_usage", lambda: usage_read(READINGS))
    check = doctor.check_llm_pacing()
    assert check.status == "WARN"
    assert "collection is off" in check.summary
    assert any("usage_metrics.enabled" in step for step in check.next_steps)


def test_doctor_ignores_overrides_suspended_by_hard_disables(monkeypatch):
    disable = TemporaryProviderDisable(2, "claude", NOW - 1, None, "test", "hard")
    context = provider_routing_context_from_parts(
        {"claude": disable}, None, captured_at=NOW
    )
    override = TemporaryLLMOverride("claude", "opus", "opus", NOW - 1, None, "test")
    monkeypatch.setattr(pacing, "peek_provider_routing_context", lambda now: context)
    monkeypatch.setattr(
        pacing,
        "peek_active_alias_overrides",
        lambda now: {"large": override, "setting:default_model": override},
    )
    monkeypatch.setattr(doctor, "load_provider_usage", lambda: usage_read(READINGS))
    assert doctor.check_llm_pacing().status == "OK"
