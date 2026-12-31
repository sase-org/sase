"""Tests for parsing axe lumberjack and chop config."""

from unittest.mock import patch

import pytest

from sase.axe.config import (
    AxeConfigError,
    ChopConfig,
    _parse_duration,
    _parse_lumberjacks,
)
from sase.macro.queue_directive import QueueCapacityMultiplier


def test_parse_lumberjacks_skips_non_dict_entries() -> None:
    """Test that non-dict entries are skipped."""
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 1,
            "chops": [],
        },
        "bad": "not a dict",
    }
    result = _parse_lumberjacks(raw)
    assert len(result) == 1
    assert "hooks" in result


def test_parse_lumberjacks_round_trips_description() -> None:
    raw = {
        "checks": {
            "description": "Poll slower checks every five minutes",
            "interval": 300,
            "chops": [],
        }
    }

    result = _parse_lumberjacks(raw)

    assert result["checks"].description == "Poll slower checks every five minutes"


def test_parse_lumberjacks_caches_normalized_description_parts() -> None:
    raw = {
        "checks": {
            "description": "  Poll slower checks  \r\n\r\n  Every five minutes.  ",
            "interval": 300,
            "chops": {
                "audit": {"description": "Audit releases\n\nCheck tags and artifacts."}
            },
        }
    }

    lumberjack = _parse_lumberjacks(raw)["checks"]

    assert lumberjack.description_summary == "Poll slower checks"
    assert lumberjack.description_body == "  Every five minutes."
    assert lumberjack.chops[0].description_summary == "Audit releases"
    assert lumberjack.chops[0].description_body == "Check tags and artifacts."


def test_chop_config_run_every_defaults_to_none() -> None:
    """Test that run_every defaults to None (run every tick)."""
    chop = ChopConfig(name="test", description="")
    assert chop.run_every is None


def test_parse_duration_seconds() -> None:
    """Test parsing duration with seconds unit."""
    assert _parse_duration("30s") == 30


def test_parse_duration_minutes() -> None:
    """Test parsing duration with minutes unit."""
    assert _parse_duration("60m") == 3600


def test_parse_duration_hours() -> None:
    """Test parsing duration with hours unit."""
    assert _parse_duration("2h") == 7200


def test_parse_duration_days_and_compound_values() -> None:
    assert _parse_duration("1d2h30m") == 95_400


def test_parse_duration_invalid() -> None:
    """Test that invalid duration values return None."""
    assert _parse_duration("bad") is None
    assert _parse_duration(60) is None
    assert _parse_duration("") is None
    assert _parse_duration("10x") is None


def test_parse_lumberjacks_run_every_from_dict() -> None:
    """Test that run_every is parsed from duration string in dict chop entries."""
    raw = {
        "checks": {
            "description": "Run slower checks",
            "interval": 60,
            "chops": [
                {
                    "name": "slow_check",
                    "description": "Run a throttled check",
                    "run_every": "5m",
                }
            ],
        },
    }
    result = _parse_lumberjacks(raw)
    assert result["checks"].chops[0].run_every == 300


def test_parse_lumberjacks_normalizes_declarative_chop_policy() -> None:
    raw = {
        "checks": {
            "description": "Run declarative policy checks",
            "interval": 60,
            "chops": [
                {
                    "name": "audit",
                    "description": "Audit configured changes",
                    "inhibit_if": {
                        "patch": {"name_prefix": "audit_"},
                        "agent_hood": [{"hood": "audit"}],
                        "agent_clan": {"name_prefix": "toobig-"},
                    },
                    "trigger": {
                        "git.commits_since": {
                            "project": "sase",
                            "threshold": 5,
                            "checkpoint": "on_action_success",
                        }
                    },
                    "once_per": {"key": "audit:{proposal.id}", "capacity": 50},
                }
            ],
        }
    }

    chop = _parse_lumberjacks(raw)["checks"].chops[0]

    assert chop.inhibit_if == [
        {"provider": "patch", "name_prefix": "audit_"},
        {"provider": "agent_hood", "hood": "audit"},
        {"provider": "agent_clan", "name_prefix": "toobig-"},
    ]
    assert chop.trigger == {
        "provider": "git.commits_since",
        "project": "sase",
        "threshold": 5,
        "checkpoint_policy": "on_action_success",
    }
    assert chop.once_per == {"key": "audit:{proposal.id}", "capacity": 50}


def test_parse_lumberjacks_normalizes_fs_trigger_policy() -> None:
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 5,
            "chops": [
                {
                    "name": "hook_checks",
                    "description": "Check hook state",
                    "trigger": {
                        "fs": {
                            "paths": [
                                "axe/lumberjacks/hooks",
                                {"path": "axe/lumberjacks/hooks", "glob": "*.json"},
                            ],
                            "max_quiet": "5m",
                        }
                    },
                }
            ],
        }
    }

    chop = _parse_lumberjacks(raw)["hooks"].chops[0]

    assert chop.trigger == {
        "provider": "fs",
        "paths": [
            "axe/lumberjacks/hooks",
            {"path": "axe/lumberjacks/hooks", "glob": "*.json"},
        ],
        "max_quiet": "5m",
    }


def test_parse_lumberjacks_map_form_merges_env_and_expands_literal_targets() -> None:
    raw = {
        "docs": {
            "description": "Refresh project documentation",
            "interval": 60,
            "env": {
                "SHARED": "lumberjack",
                "TOKEN": {"env": "DOCS_TOKEN"},
            },
            "chops": {
                "refresh_docs": {
                    "description": "Refresh project documentation",
                    "script": "sase_chop_refresh_docs",
                    "env": {"SHARED": "chop"},
                    "vars": {"prompt": "Update docs"},
                    "for_each": [
                        {
                            "name": "sase-core",
                            "workspace": "gh:sase-org/sase-core",
                            "overrides": {"run_every": "1h30m"},
                        },
                        {"name": "sase"},
                    ],
                },
                "retired": {
                    "description": "Retain a disabled documentation check",
                    "enabled": False,
                },
            },
        }
    }

    docs = _parse_lumberjacks(raw)["docs"]

    assert [chop.name for chop in docs.chops] == [
        "refresh_docs[sase-core]",
        "refresh_docs[sase]",
        "retired",
    ]
    core = docs.chops[0]
    assert core.parent_name == "refresh_docs"
    assert core.script_name == "sase_chop_refresh_docs"
    assert core.target_key == "sase-core"
    assert core.target["workspace"] == "gh:sase-org/sase-core"
    assert core.run_every == 5400
    assert core.env == {"SHARED": "chop", "TOKEN": {"env": "DOCS_TOKEN"}}
    assert core.vars == {"prompt": "Update docs"}
    assert docs.chops[-1].enabled is False
    assert docs.chop_names == ["refresh_docs[sase-core]", "refresh_docs[sase]"]


def test_parse_lumberjacks_project_source_uses_target_templates() -> None:
    raw = {
        "docs": {
            "description": "Refresh project documentation",
            "interval": 60,
            "chops": {
                "refresh_docs": {
                    "description": "Refresh project documentation",
                    "trigger": {
                        "git.commits_since": {
                            "project": "{target.name}",
                            "threshold": 5,
                        }
                    },
                    "for_each": {"source": "projects", "names": ["sase"]},
                }
            },
        }
    }
    rows = [
        {
            "name": "sase",
            "project": "gh_sase-org__sase",
            "vcs": "gh",
            "workspace": "gh:sase-org/sase",
            "enabled": True,
        },
        {"name": "other", "vcs": "git", "enabled": True},
    ]

    with patch("sase.axe.config._project_target_rows", return_value=rows):
        chop = _parse_lumberjacks(raw)["docs"].chops[0]

    assert chop.name == "refresh_docs[sase]"
    assert chop.trigger["project"] == "sase"
    assert chop.target["workspace"] == "gh:sase-org/sase"


def test_parse_lumberjacks_revalidates_rendered_target_templates() -> None:
    raw = {
        "docs": {
            "description": "Refresh project documentation",
            "interval": 60,
            "chops": {
                "refresh_docs": {
                    "description": "Refresh project documentation",
                    "trigger": {
                        "git.commits_since": {
                            "project": "{target.project}",
                            "threshold": 5,
                        }
                    },
                    "for_each": [{"name": "missing-project", "project": ""}],
                }
            },
        }
    }

    with pytest.raises(AxeConfigError, match="must be a non-blank string"):
        _parse_lumberjacks(raw)


def test_parse_lumberjacks_wraps_target_expansion_errors() -> None:
    raw = {
        "docs": {
            "description": "Refresh project documentation",
            "interval": 60,
            "chops": {
                "refresh_docs": {
                    "description": "Refresh project documentation",
                    "for_each": [{"name": "sase"}, {"name": "sase"}],
                }
            },
        }
    }

    with pytest.raises(AxeConfigError, match="target_expansion_failed"):
        _parse_lumberjacks(raw)


def test_parse_lumberjacks_run_every_invalid_becomes_none() -> None:
    """Test that invalid run_every values become None (run every tick)."""
    raw = {
        "checks": {
            "description": "Run cadence parsing checks",
            "interval": 60,
            "chops": [
                {
                    "name": "bare_int",
                    "description": "Check integer cadence parsing",
                    "run_every": 60,
                },
                {
                    "name": "bad_string",
                    "description": "Check invalid cadence parsing",
                    "run_every": "bad",
                },
                {
                    "name": "missing",
                    "description": "Check missing cadence parsing",
                },
            ],
        },
    }
    result = _parse_lumberjacks(raw)
    for chop in result["checks"].chops:
        assert chop.run_every is None


def test_parse_lumberjacks_map_chops_get_default_run_every() -> None:
    """Test that map-form chops get default run_every=None."""
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 1,
            "chops": {
                "hook_checks": {
                    "description": "Check hooks",
                }
            },
        },
    }
    result = _parse_lumberjacks(raw)
    assert result["hooks"].chops[0].run_every is None


def test_parse_lumberjacks_chop_timeout() -> None:
    """Test that chop_timeout is parsed from the lumberjack config."""
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 5,
            "chop_timeout": "30s",
            "chops": [
                {
                    "name": "hook_checks",
                    "description": "Check hooks",
                }
            ],
        },
    }
    result = _parse_lumberjacks(raw)
    assert result["hooks"].chop_timeout == 30


def test_parse_lumberjacks_chop_timeout_defaults_to_none() -> None:
    """Test that missing chop_timeout defaults to None."""
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 5,
            "chops": [],
        },
    }
    result = _parse_lumberjacks(raw)
    assert result["hooks"].chop_timeout is None


def test_parse_lumberjacks_wait_runners() -> None:
    raw = {
        "checks": {
            "description": "Run checks when the machine is quiet",
            "interval": 60,
            "wait_runners": 0,
            "chops": [],
        },
    }

    result = _parse_lumberjacks(raw)

    assert result["checks"].wait_runners == 0


@pytest.mark.parametrize("share", ["0.5x", ".5x", "1/2"])
def test_parse_lumberjacks_wait_runners_share(share: str) -> None:
    raw = {
        "checks": {
            "description": "Run checks on half of the machine",
            "interval": 60,
            "wait_runners": share,
            "chops": [],
        },
    }

    result = _parse_lumberjacks(raw)

    assert result["checks"].wait_runners == QueueCapacityMultiplier(0.5)


def test_parse_lumberjacks_wait_runners_defaults_to_none() -> None:
    raw = {
        "checks": {
            "description": "Run checks at the global runner limit",
            "interval": 60,
            "chops": [],
        },
    }

    result = _parse_lumberjacks(raw)

    assert result["checks"].wait_runners is None


def test_parse_lumberjacks_per_chop_timeout() -> None:
    """Test that per-chop timeout is parsed from dict chop entries."""
    raw = {
        "hooks": {
            "description": "Run hook checks",
            "interval": 5,
            "chops": [
                {
                    "name": "slow_chop",
                    "description": "Run a slow check",
                    "timeout": "10s",
                },
                {
                    "name": "fast_chop",
                    "description": "Run a fast check",
                },
            ],
        },
    }
    result = _parse_lumberjacks(raw)
    assert result["hooks"].chops[0].timeout == 10
    assert result["hooks"].chops[1].timeout is None


# --- project-target fingerprints ---------------------------------------------


def _project_row(
    name: str,
    *,
    workspace_dir: str | None = None,
    launchable: bool = True,
) -> dict[str, object]:
    return {
        "name": name,
        "project": name,
        "vcs": "gh",
        "workspace": f"gh:bobs-org/{name}",
        "workspace_dir": workspace_dir or f"/workspaces/{name}",
        "enabled": True,
        "launchable": launchable,
    }


def _routines_with_project_jobs(*, mirror_enabled: bool = True) -> dict[str, object]:
    return {
        "external_mirror": {
            "description": "Mirror external trackers",
            "interval": 900,
            "chops": {
                "external_issue_mirror": {
                    "description": "Mirror issues",
                    "enabled": mirror_enabled,
                    "for_each": {"source": "projects"},
                },
                "external_pr_mirror": {
                    "description": "Mirror pull requests",
                    "enabled": mirror_enabled,
                    "for_each": {"source": "projects"},
                },
            },
        },
        "checks": {
            "description": "Run checks",
            "interval": 300,
            "chops": {"hook_checks": {"description": "Check hooks"}},
        },
    }


def _fingerprint_for(rows: list[dict[str, object]]) -> str | None:
    from sase.axe._config_targets import parse_lumberjacks

    parsed = parse_lumberjacks(
        _routines_with_project_jobs(), project_target_rows=lambda: rows
    )
    return parsed["external_mirror"].project_targets_fingerprint


def test_project_targets_fingerprint_is_none_without_project_sourced_jobs() -> None:
    from sase.axe._config_targets import parse_lumberjacks

    parsed = parse_lumberjacks(
        _routines_with_project_jobs(mirror_enabled=False),
        project_target_rows=lambda: pytest.fail("no enabled job reads projects"),
    )

    assert parsed["external_mirror"].project_targets_fingerprint is None
    assert parsed["checks"].project_targets_fingerprint is None


def test_project_targets_fingerprint_is_set_from_one_row_load_per_parse() -> None:
    from sase.axe._config_targets import (
        parse_lumberjacks,
        project_targets_fingerprint,
    )

    rows = [_project_row("sase"), _project_row("bob-sase")]
    calls: list[int] = []

    def _loader() -> list[dict[str, object]]:
        calls.append(1)
        return rows

    parsed = parse_lumberjacks(
        _routines_with_project_jobs(), project_target_rows=_loader
    )

    assert len(calls) == 1
    mirror = parsed["external_mirror"]
    assert mirror.project_targets_fingerprint == project_targets_fingerprint(rows)
    assert sorted(mirror.chop_names) == [
        "external_issue_mirror[bob-sase]",
        "external_issue_mirror[sase]",
        "external_pr_mirror[bob-sase]",
        "external_pr_mirror[sase]",
    ]
    assert parsed["checks"].project_targets_fingerprint is None


def test_project_targets_fingerprint_ignores_row_order() -> None:
    rows = [_project_row("sase"), _project_row("bob-sase"), _project_row("zed")]

    assert _fingerprint_for(rows) == _fingerprint_for(list(reversed(rows)))


@pytest.mark.parametrize(
    ("changed_rows", "expected_drift"),
    [
        ([_project_row("sase")], "removed: bob-sase"),
        (
            [_project_row("sase"), _project_row("bob-sase"), _project_row("sase-bob")],
            "added: sase-bob",
        ),
        (
            [
                _project_row("sase"),
                _project_row("bob-sase", workspace_dir="/moved/bob-sase"),
            ],
            "changed: bob-sase",
        ),
        (
            [_project_row("sase"), _project_row("bob-sase", launchable=False)],
            "changed: bob-sase",
        ),
    ],
    ids=["disabled", "added", "moved", "not-launchable"],
)
def test_project_targets_fingerprint_changes_with_project_state(
    changed_rows: list[dict[str, object]], expected_drift: str
) -> None:
    from sase.axe._config_targets import describe_project_target_drift

    baseline = _fingerprint_for([_project_row("sase"), _project_row("bob-sase")])
    assert baseline is not None

    assert _fingerprint_for(changed_rows) != baseline
    assert describe_project_target_drift(baseline, changed_rows) == expected_drift


def test_project_target_drift_names_a_rename_as_added_and_removed() -> None:
    from sase.axe._config_targets import (
        describe_project_target_drift,
        project_targets_fingerprint,
    )

    baseline = project_targets_fingerprint([_project_row("bob-sase")])

    assert (
        describe_project_target_drift(baseline, [_project_row("sase-bob")])
        == "added: sase-bob; removed: bob-sase"
    )
