"""Config schema coverage for Axe chops and Telegram settings."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

from sase.core.axe_chop_facade import validate_axe_config

from tests._config_schema_helpers import REPO_ROOT, schema


def _validate(config: dict[str, Any]) -> None:
    Draft7Validator(schema()).validate(config)


def test_config_schema_accepts_script_chops_and_compound_durations() -> None:
    _validate(
        {
            "axe": {
                "lumberjacks": {
                    "checks": {
                        "description": "Run automated schema checks",
                        "interval": 1,
                        "chop_timeout": "1d2h30m",
                        "wait_runners": 0,
                        "chops": [
                            {
                                "name": "custom_check",
                                "description": "Run a custom schema check",
                                "script": "custom-check",
                                "run_every": "1h30m",
                                "timeout": "45s",
                            }
                        ],
                    }
                }
            }
        }
    )


def test_config_schema_accepts_script_jobs_and_canonical_routines() -> None:
    _validate(
        {
            "axe": {
                "routines": {
                    "checks": {
                        "description": "Run automated schema checks",
                        "interval": 1,
                        "job_timeout": "1d2h30m",
                        "wait_runners": 0,
                        "jobs": [
                            {
                                "name": "custom_check",
                                "description": "Run a custom schema check",
                                "script": "sase_job_custom_check",
                                "run_every": "1h30m",
                                "timeout": "45s",
                            }
                        ],
                    }
                }
            }
        }
    )


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        *(
            (value, True)
            for value in (0, 3, 20, "0.5x", ".5x", "1x", "1.25x", "00.50x")
        ),
        *((value, True) for value in ("1/2", "20/32", "3/2", "1/1000", "01/02")),
        *((value, False) for value in (-1, 1.5, True, None, [], "", "1", "20")),
        *((value, False) for value in ("0x", "0.00x", "0.625x", "1.x", "x", "0.5X")),
        *((value, False) for value in ("-1x", "+1x", " 0.5x", "0.5x ", "1e1x")),
        *((value, False) for value in ("0/4", "4/0", "1/1001", "3/4x", "1 / 2")),
        *((value, False) for value in ("/2", "1/", "1/2/3", "many")),
    ],
)
def test_wait_runners_schema_and_core_accept_the_same_values(
    value: object, valid: bool
) -> None:
    config = {
        "axe": {
            "routines": {
                "checks": {
                    "description": "Run automated schema checks",
                    "interval": 1,
                    "wait_runners": value,
                }
            }
        }
    }

    schema_errors = list(Draft7Validator(schema()).iter_errors(config))
    core_diagnostics = validate_axe_config(config)

    assert (not schema_errors) is valid
    assert [item["code"] for item in core_diagnostics] == (
        [] if valid else ["invalid_wait_runners"]
    )


def test_config_schema_accepts_declarative_chop_policies() -> None:
    _validate(
        {
            "axe": {
                "lumberjacks": {
                    "checks": {
                        "description": "Run policy schema checks",
                        "interval": 60,
                        "chops": [
                            {
                                "name": "audit",
                                "description": "Audit configured changes",
                                "inhibit_if": {
                                    "patch": {
                                        "name_prefix": "audit_",
                                        "statuses": ["WIP", "Ready"],
                                    },
                                    "agent_hood": {"hood": "audit"},
                                    "agent_clan": {"name_prefix": "toobig-"},
                                    "agent_runners": {"max": 0},
                                },
                                "trigger": {
                                    "git.commits_since": {
                                        "project": "sase",
                                        "threshold": 20,
                                        "checkpoint_policy": "on_action_success",
                                    }
                                },
                                "once_per": {
                                    "key": "audit:{proposal.id}",
                                    "capacity": 100,
                                },
                            }
                        ],
                    }
                }
            }
        }
    )


@pytest.mark.parametrize(
    ("trigger", "valid"),
    [
        ({"provider": "process_exit", "max_quiet": "60s"}, True),
        ({"process_exit": {"max_quiet": "60s"}}, True),
        ({"process_exit": {}}, False),
        ({"process_exit": {"max_quiet": "60s", "paths": ["x"]}}, False),
    ],
)
@pytest.mark.parametrize("group", ["lumberjacks", "routines"])
def test_config_schema_process_exit_trigger(
    trigger: dict[str, object], valid: bool, group: str
) -> None:
    job = {"name": "cleanup", "description": "Clean up", "trigger": trigger}
    config = {"axe": {group: {"hooks": {"description": "Hooks", "jobs": [job]}}}}
    if valid:
        _validate(config)
    else:
        with pytest.raises(ValidationError):
            _validate(config)


def test_config_schema_accepts_fs_trigger() -> None:
    _validate(
        {
            "axe": {
                "lumberjacks": {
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
                                            {
                                                "path": "axe/lumberjacks/hooks",
                                                "glob": "*.json",
                                            },
                                        ],
                                        "max_quiet": "5m",
                                    }
                                },
                            }
                        ],
                    }
                }
            }
        }
    )


def test_config_schema_rejects_fs_trigger_missing_max_quiet() -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "axe": {
                    "lumberjacks": {
                        "hooks": {
                            "description": "Run hook checks",
                            "interval": 5,
                            "chops": [
                                {
                                    "name": "hook_checks",
                                    "description": "Check hook state",
                                    "trigger": {
                                        "fs": {"paths": ["axe/lumberjacks/hooks"]}
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        )


def test_config_schema_rejects_fs_trigger_empty_paths() -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "axe": {
                    "lumberjacks": {
                        "hooks": {
                            "description": "Run hook checks",
                            "interval": 5,
                            "chops": [
                                {
                                    "name": "hook_checks",
                                    "description": "Check hook state",
                                    "trigger": {"fs": {"paths": [], "max_quiet": "5m"}},
                                }
                            ],
                        }
                    }
                }
            }
        )


def test_config_schema_rejects_negative_agent_runners_max() -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "axe": {
                    "lumberjacks": {
                        "checks": {
                            "description": "Run policy schema checks",
                            "interval": 60,
                            "chops": [
                                {
                                    "name": "audit",
                                    "description": "Audit configured changes",
                                    "inhibit_if": {
                                        "agent_runners": {"max": -1},
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        )


def test_config_schema_accepts_keyed_chops_secret_refs_and_targets() -> None:
    _validate(
        {
            "axe": {
                "lumberjacks": {
                    "docs": {
                        "description": "Refresh project documentation",
                        "interval": 60,
                        "env": {
                            "TOKEN": {"env": "DOCS_TOKEN"},
                            "CHAT_ID": {"file": "~/.secrets/chat-id"},
                            "PASSWORD": {"pass": "services/docs"},
                        },
                        "chops": {
                            "refresh_docs": {
                                "description": "Refresh project documentation",
                                "script": "sase_chop_refresh_docs",
                                "enabled": True,
                                "vars": {"prompt": "Update docs"},
                                "for_each": {
                                    "source": "projects",
                                    "filters": {
                                        "names": ["sase"],
                                        "vcs": "gh",
                                    },
                                },
                            },
                            "old": {
                                "description": "Retain a disabled documentation check",
                                "enabled": False,
                            },
                        },
                    }
                }
            }
        }
    )


def test_config_schema_rejects_invalid_chop_secret_reference() -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "axe": {
                    "lumberjacks": {
                        "checks": {
                            "description": "Run secret reference checks",
                            "chops": {
                                "audit": {
                                    "description": "Audit secret references",
                                    "env": {
                                        "TOKEN": {
                                            "env": "TOKEN",
                                            "file": "/tmp/token",
                                        }
                                    },
                                }
                            },
                        }
                    }
                }
            }
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("agent", "do work"),
        ("xprompt", "#!workflow"),
        ("run_every", "0s"),
        ("timeout", "1.5m"),
    ],
)
def test_config_schema_rejects_removed_or_invalid_chop_fields(
    field: str,
    value: str,
) -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "axe": {
                    "lumberjacks": {
                        "checks": {
                            "description": "Run invalid-field checks",
                            "interval": 1,
                            "chops": [
                                {
                                    "name": "custom_check",
                                    "description": "Run a custom schema check",
                                    field: value,
                                }
                            ],
                        }
                    }
                }
            }
        )


def test_config_schema_requires_nonblank_axe_descriptions() -> None:
    config_schema = schema()
    chop_schema = config_schema["definitions"]["axeChop"]
    lumberjack_schema = config_schema["properties"]["axe"]["properties"]["lumberjacks"][
        "additionalProperties"
    ]
    list_chop_schema = lumberjack_schema["properties"]["chops"]["items"]["oneOf"][1]

    assert chop_schema["required"] == ["description"]
    assert chop_schema["properties"]["description"]["minLength"] == 1
    assert chop_schema["properties"]["description"]["maxLength"] == 2000
    assert lumberjack_schema["required"] == ["description"]
    assert lumberjack_schema["properties"]["description"]["minLength"] == 1
    assert lumberjack_schema["properties"]["description"]["maxLength"] == 2000
    assert list_chop_schema["required"] == ["name", "description"]
    assert list_chop_schema["properties"]["description"]["minLength"] == 1
    assert list_chop_schema["properties"]["description"]["maxLength"] == 2000


@pytest.mark.parametrize(
    "config",
    [
        {
            "axe": {
                "lumberjacks": {
                    "checks": {
                        "chops": {
                            "audit": {
                                "description": "Audit configured changes",
                            }
                        }
                    }
                }
            }
        },
        {
            "axe": {
                "lumberjacks": {
                    "checks": {
                        "description": "Run audit checks",
                        "chops": {"audit": {}},
                    }
                }
            }
        },
    ],
)
def test_config_schema_rejects_missing_axe_descriptions(
    config: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        _validate(config)


def test_config_schema_accepts_telegram_commands() -> None:
    _validate(
        {
            "telegram": {
                "commands": {
                    "tasks": {
                        "description": "Obsidian tasks dashboard as a PDF",
                        "run": "~/bin/tg_cmd_tasks --note dash.md",
                        "output": "pdf",
                        "timeout": "90s",
                    }
                }
            }
        }
    )


@pytest.mark.parametrize(
    "name",
    ["Tasks", "tasks-report", "", "a" * 33],
)
def test_config_schema_rejects_invalid_telegram_command_names(name: str) -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "telegram": {
                    "commands": {
                        name: {
                            "description": "Tasks dashboard",
                            "run": "tg_cmd_tasks",
                        }
                    }
                }
            }
        )


@pytest.mark.parametrize("missing", ["description", "run"])
def test_config_schema_requires_telegram_command_fields(missing: str) -> None:
    command = {
        "description": "Tasks dashboard",
        "run": "tg_cmd_tasks",
    }
    del command[missing]

    with pytest.raises(ValidationError):
        _validate({"telegram": {"commands": {"tasks": command}}})


def test_config_schema_rejects_invalid_telegram_command_output() -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "telegram": {
                    "commands": {
                        "tasks": {
                            "description": "Tasks dashboard",
                            "run": "tg_cmd_tasks",
                            "output": "document",
                        }
                    }
                }
            }
        )


@pytest.mark.parametrize("timeout", ["90", "1d", "1.5m", "soon"])
def test_config_schema_rejects_invalid_telegram_command_timeout(
    timeout: str,
) -> None:
    with pytest.raises(ValidationError):
        _validate(
            {
                "telegram": {
                    "commands": {
                        "tasks": {
                            "description": "Tasks dashboard",
                            "run": "tg_cmd_tasks",
                            "timeout": timeout,
                        }
                    }
                }
            }
        )


def _telegram_group() -> dict[str, Any]:
    return {
        "chat_id": "-1001234567890",
        "owner_id": "1234567890",
        "default": "athena",
        "machines": {
            "athena": {"bot": "sase_athena_bot"},
            "apollo": {"bot": "sase_apollo_bot"},
            "mac": {
                "bot": "sase_mac_bot",
                "machine_name": "kellys_mbp",
                "host": "kellys-macbook-pro",
            },
        },
    }


def test_config_schema_accepts_telegram_group() -> None:
    _validate({"telegram": {"group": _telegram_group()}})


def test_config_schema_accepts_telegram_group_beside_commands() -> None:
    _validate({"telegram": {"commands": {}, "group": _telegram_group()}})


def test_telegram_group_has_no_default() -> None:
    assert "default" not in schema()["properties"]["telegram"]["properties"]["group"]
    defaults = yaml.safe_load(
        (REPO_ROOT / "src/sase/default_config.yml").read_text(encoding="utf-8")
    )
    assert "group" not in defaults["telegram"]


@pytest.mark.parametrize("missing", ["chat_id", "owner_id", "default", "machines"])
def test_config_schema_requires_telegram_group_fields(missing: str) -> None:
    group = _telegram_group()
    del group[missing]

    with pytest.raises(ValidationError):
        _validate({"telegram": {"group": group}})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("chat_id", -1001234567890),
        ("chat_id", "1234567890"),
        ("chat_id", "@sase_group"),
        ("chat_id", ""),
        ("owner_id", 1234567890),
        ("owner_id", "-1234567890"),
        ("owner_id", "bbugyi"),
        ("owner_id", ""),
        ("default", "Athena"),
        ("default", "all"),
        ("default", ""),
        ("machines", {}),
        ("machines", ["athena", "apollo"]),
        ("topic_id", "7"),
    ],
)
def test_config_schema_rejects_invalid_telegram_group_values(
    key: str, value: Any
) -> None:
    with pytest.raises(ValidationError):
        _validate({"telegram": {"group": {**_telegram_group(), key: value}}})


@pytest.mark.parametrize("name", ["athena", "apollo2", "kellys_mbp", "allan"])
def test_config_schema_accepts_telegram_group_machine_names(name: str) -> None:
    group = _telegram_group()
    group["default"] = name
    group["machines"] = {name: {"bot": "sase_athena_bot"}}

    _validate({"telegram": {"group": group}})


@pytest.mark.parametrize("name", ["Apollo", "kellys-mbp", "@apollo", "a b", "", "all"])
def test_config_schema_rejects_invalid_telegram_group_machine_names(name: str) -> None:
    group = _telegram_group()
    group["machines"][name] = {"bot": "sase_other_bot"}

    with pytest.raises(ValidationError):
        _validate({"telegram": {"group": group}})


@pytest.mark.parametrize(
    "machine",
    [
        {},
        {"machine_name": "apollo", "host": "apollo"},
        {"bot": "@sase_apollo_bot"},
        {"bot": "bot"},
        {"bot": ""},
        {"bot": "sase_apollo_bot", "machine_name": "kellys-mbp"},
        {"bot": "sase_apollo_bot", "machine_name": ""},
        {"bot": "sase_apollo_bot", "host": "kellys-macbook-pro.example.ts.net"},
        {"bot": "sase_apollo_bot", "host": "Kelly's MacBook Pro"},
        {"bot": "sase_apollo_bot", "host": ""},
        {"bot": "sase_apollo_bot", "token": "secret"},
        "sase_apollo_bot",
    ],
)
def test_config_schema_rejects_invalid_telegram_group_machines(machine: Any) -> None:
    group = _telegram_group()
    group["machines"]["apollo"] = machine

    with pytest.raises(ValidationError):
        _validate({"telegram": {"group": group}})
