"""First-launch policy for the existing, serialized project add executor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sase.core.project_onboarding_facade import check_automatic_project_add
from sase.project_display_names import refresh_project_display_snapshot
from sase.project_management import project_management_status
from sase.project_onboarding._apply_effects import StepBlocked
from sase.project_onboarding.apply import apply_plan
from sase.project_onboarding.configured import (
    ConfiguredProject,
    configured_by_name,
    load_configured_catalog,
    normalized_path,
)
from sase.project_onboarding.facts import usable_checkout
from sase.project_onboarding.journal import lookup_journal, ownership_facts
from sase.project_onboarding.planning import storage_policy
from sase.project_tags import (
    ProjectTagError,
    load_project_tag_catalog,
    scan_project_tags_with_catalog,
)
from sase.workspace_provider._hookspec import ParsedRepoRef


def setup_configured_project(
    project: ConfiguredProject,
    *,
    requested_tag: str | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    lock_timeout: float = 900.0,
) -> str:
    """Return the verified project key or raise ProjectTagError.

    Pass the row selected at submission or approval, including its original
    provider, identity and key. For an alias, pass the spelling used as well.
    Progress uses apply events, including one running "wait" step on contention.
    The default wait outlasts the provider's ten-minute clone timeout.
    """
    if project.error or not project.parsed:
        raise ProjectTagError(project.error or f"Invalid project +{project.name}")
    automatic = AutomaticAdd(
        project.name,
        project.project_key,
        project.parsed,
        (requested_tag or project.name).removeprefix("+"),
    )
    result = apply_plan(
        automatic.request(project),
        automatic=automatic,
        emit=emit if emit is not None else lambda _: None,
        lock_timeout=lock_timeout,
    )
    if result["status"] != "ok":
        raise ProjectTagError(f"Could not set up +{project.name}: {result['message']}")
    return project.project_key


@dataclass(frozen=True)
class AutomaticAdd:
    """The original binding stays fixed while a waiter reloads local facts."""

    name: str
    project_key: str
    parsed: ParsedRepoRef
    tag: str

    def request(self, project: ConfiguredProject) -> dict[str, Any]:
        return {
            "mode": "add",
            "actor": "agent",
            "target": {**asdict(self.parsed), "configured": True},
            "requested": {
                "name": project.name,
                "aliases": list(project.aliases),
                "setup": "off",
                "make_current": False,
            },
        }

    def check(self, facts: Mapping[str, Any] | None = None) -> ConfiguredProject:
        """Recheck the locked binding, including the actual local marker."""
        catalog = load_configured_catalog()
        project = configured_by_name(catalog.projects, self.name)
        checkout = Path(self.parsed.checkout_dir).expanduser()
        required = storage_policy(self.parsed.workflow_type) == "separate_repo"
        registered = project and project.status in {"ready", "update"}
        matching = facts and facts["checkout"]["state"] == "matching"
        managed = None
        if required and (registered or matching):
            marker = project_management_status(checkout / "sase" / "sase.yml")
            managed = marker.valid and marker.is_sase_managed
        match = check_automatic_project_add(
            catalog.entries,
            catalog.records,
            {
                "name": self.name,
                "workflow_type": self.parsed.workflow_type,
                "identity_key": self.parsed.identity_key,
                "project_key": self.project_key,
            },
            requires_management=required,
            remote=facts["remote"] if facts else None,
            local_managed=managed,
        )
        if blocker := match["blocker"]:
            raise StepBlocked(f"{blocker['message']} {blocker['hint']}".strip())
        if (
            not project
            or not project.parsed
            or normalized_path(project.parsed.checkout_dir) != str(checkout.resolve())
        ):
            raise StepBlocked(f"The checkout for +{self.name} changed. Launch again.")
        if match["record_index"] is not None and not usable_checkout(checkout):
            raise StepBlocked(
                f"Repair the checkout for +{self.name} at {checkout} before launching."
            )
        return project

    def check_journal(self, *, fingerprint: str = "") -> None:
        """Never adopt another add/create's unfinished management work."""
        identity = self.parsed.identity_key
        journal = lookup_journal(identity)
        if not journal or journal["status"] not in {"running", "failed"}:
            return
        previous = str(journal.get("intent_fingerprint") or "")
        ownership = ownership_facts(identity, previous) or {}
        if ownership.get("management_incomplete") or (
            fingerprint and previous != fingerprint and not journal.get("automatic")
        ):
            raise StepBlocked(
                f"Onboarding for +{self.name} is unfinished. Resume the original "
                "project add or create command before launching."
            )

    def check_tag(self, project: ConfiguredProject) -> None:
        """Verify the submitted spelling using the same resolver as launch."""
        catalog = load_project_tag_catalog(refresh=True)
        tags = scan_project_tags_with_catalog(f"+{self.tag}", catalog)
        error = StepBlocked(
            f"+{self.tag} no longer resolves to {project.repo}. Check the project configuration."
        )
        if (
            len(tags) != 1
            or tags[0]["name"] != self.tag
            or self.tag.casefold() in catalog.errors
        ):
            raise error
        resolution = tags[0]["resolution"]
        if not isinstance(resolution, dict) or resolution["kind"] != "resolved":
            raise error
        target = catalog.target(resolution["target_index"])
        if (
            target.key != self.project_key
            or target.workflow_type != self.parsed.workflow_type
        ):
            raise error
        if project.status == "not_set_up":
            if target.state != "not_set_up":
                raise error
        elif (
            target.state != "enabled"
            or not target.launchable
            or normalized_path(target.workspace_dir or "")
            != normalized_path(self.parsed.checkout_dir)
        ):
            raise error

    def verify(self, project: ConfiguredProject | None = None) -> None:
        project = project or self.check()
        if project.status != "ready":
            raise StepBlocked(
                f"Registration or naming for +{self.name} is incomplete. Launch again."
            )
        self.check_tag(project)
        refresh_project_display_snapshot()
