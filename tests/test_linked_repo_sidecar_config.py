"""Tests for parsing the bucketed ``repos.sidecar`` configuration form."""

from __future__ import annotations

from pathlib import Path

import pytest
from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

from sase._linked_repo_config import (
    configured_sidecar_roles,
    merged_sidecar_entries_from_config,
)
from sase._linked_repo_config_state import (
    _merge_resolution_config as merge_resolution_config,
)
from tests._config_schema_helpers import schema
from tests._linked_repo_resolution_helpers import _set_github_origin


def test_schema_accepts_attachments_private_under_builtin_only() -> None:
    """The reserved role is a builtin key and never a custom document role."""
    validator = Draft7Validator(schema())
    validator.validate({"repos": {"sidecar": {"builtin": {"attachments-private": {}}}}})
    with pytest.raises(ValidationError):
        validator.validate(
            {"repos": {"sidecar": {"custom": {"attachments-private": {}}}}}
        )


def test_removed_legacy_sidecar_list_form_yields_no_entries(tmp_path: Path) -> None:
    """The list form is gone; the parser reads nothing from it."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    legacy = {
        "repos": {
            "sidecar": [
                {"name": "plans", "auto_clone": True},
                {"name": "research", "description": "Durable research."},
            ]
        }
    }

    assert (
        merged_sidecar_entries_from_config(legacy, primary_workspace_dir=str(primary))
        == []
    )


def test_bucketed_sidecar_roles_emit_builtin_order_then_configured_custom_order(
    tmp_path: Path,
) -> None:
    """Builtin roles emit in canonical order; custom roles keep config order."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config = {
        "repos": {
            "sidecar": {
                # Deliberately authored out of canonical order.
                "builtin": {
                    "attachments-private": {},
                    "agents": {},
                    "beads": {"auto_clone": True},
                    "plans": {"auto_clone": True},
                },
                "custom": {"designs": {}, "research": {}},
            }
        }
    }

    assert configured_sidecar_roles(
        config, primary_workspace_dir=str(primary), include_hidden=True
    ) == (
        "plans",
        "beads",
        "agents",
        "attachments-private",
        "designs",
        "research",
    )


def test_bucketed_sidecar_layers_merge_per_role_key(tmp_path: Path) -> None:
    """A later layer's ``disabled`` merges into the inherited custom entry."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    merged = merge_resolution_config(
        {
            "repos": {
                "sidecar": {
                    "custom": {
                        "research": {
                            "repo": "sase-org/shared-research",
                            "visibility": "public",
                        }
                    }
                }
            }
        },
        {"repos": {"sidecar": {"custom": {"research": {"disabled": True}}}}},
    )

    entries = merged_sidecar_entries_from_config(
        merged, primary_workspace_dir=str(primary)
    )

    assert len(entries) == 1
    assert entries[0]["repo"] == "sase-org/shared-research"
    assert entries[0]["visibility"] == "public"
    assert entries[0]["disabled"] is True


def test_bucketed_sidecar_role_in_both_buckets_resolves_to_custom(
    tmp_path: Path,
) -> None:
    """``custom`` wins for a role mis-declared in both buckets."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config = {
        "repos": {
            "sidecar": {
                "builtin": {"plans": {"repo": "acme/builtin-plans"}},
                "custom": {"plans": {"repo": "acme/custom-plans"}},
            }
        }
    }

    entries = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )

    assert len(entries) == 1
    assert entries[0]["repo"] == "acme/custom-plans"


def test_auto_sync_defaults_false_and_is_independent_of_auto_clone(
    tmp_path: Path,
) -> None:
    """``auto_sync`` defaults off and does not follow ``auto_clone``."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config = {
        "repos": {
            "sidecar": {
                "builtin": {"plans": {"auto_clone": True}},
                "custom": {"research": {"auto_clone": False, "auto_sync": True}},
            }
        }
    }

    entries = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )
    by_name = {entry["name"]: entry for entry in entries}

    assert by_name["plans"]["auto_clone"] is True
    assert by_name["plans"]["auto_sync"] is False
    assert by_name["research"]["auto_clone"] is False
    assert by_name["research"]["auto_sync"] is True


def test_managed_project_defaults_builtin_plans_and_beads_to_auto_sync(
    tmp_path: Path,
) -> None:
    """Managed builtin plans/beads inherit the injected auto-sync default."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config_path = primary / "sase" / "sase.yml"
    config_path.parent.mkdir()
    config_path.write_text("is_sase_managed: true\n", encoding="utf-8")
    config = {
        "repos": {
            "sidecar": {
                "builtin": {
                    "beads": {"auto_clone": True},
                    "plans": {"auto_clone": True},
                },
                "custom": {"research": {"auto_clone": True}},
            }
        }
    }

    entries = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )
    by_name = {entry["name"]: entry for entry in entries}

    assert by_name["plans"]["auto_sync"] is True
    assert by_name["beads"]["auto_sync"] is True
    assert by_name["research"]["auto_sync"] is False


@pytest.mark.parametrize(
    "marker",
    [
        "is_sase_managed: true\n",
        "repo_type: area\n",
        "repo_type: project\nis_sase_managed: true\n",
    ],
)
def test_managed_project_respects_explicit_auto_sync_false_and_refreshes_cache(
    tmp_path: Path, marker: str
) -> None:
    """The managed marker participates in normalization and its cache key."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config_path = primary / "sase" / "sase.yml"
    config_path.parent.mkdir()
    config_path.write_text("is_sase_managed: false\n", encoding="utf-8")
    config = {
        "repos": {
            "sidecar": {
                "builtin": {
                    "beads": {},
                    "plans": {"auto_sync": False},
                }
            }
        }
    }

    before = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )
    assert {entry["name"]: entry["auto_sync"] for entry in before} == {
        "plans": False,
        "beads": False,
    }

    config_path.write_text(marker, encoding="utf-8")
    after = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )
    assert {entry["name"]: entry["auto_sync"] for entry in after} == {
        "plans": False,
        "beads": True,
    }


def test_bucketed_sidecar_skips_non_mapping_values(tmp_path: Path) -> None:
    """Runtime parsing stays forgiving; doctor is what reports bad shapes."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config = {
        "repos": {
            "sidecar": {
                "builtin": "nope",
                "custom": {"research": {}, "designs": "nope"},
            }
        }
    }

    entries = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )

    assert [entry["name"] for entry in entries] == ["research"]


def test_traversal_sidecar_role_keys_are_rejected(tmp_path: Path) -> None:
    """Role keys become clone dirnames; traversal names never enter the map."""
    primary = tmp_path / "widget"
    primary.mkdir()
    _set_github_origin(primary, "git@github.com:acme/widget.git")
    config = {
        "repos": {
            "sidecar": {
                "custom": {
                    "../evil": {"repo": "acme/evil"},
                    ".hidden": {"repo": "acme/hidden"},
                    "research": {},
                }
            }
        }
    }

    entries = merged_sidecar_entries_from_config(
        config, primary_workspace_dir=str(primary)
    )
    names = [entry["name"] for entry in entries]
    assert "../evil" not in names
    assert ".hidden" not in names
    assert "research" in names
