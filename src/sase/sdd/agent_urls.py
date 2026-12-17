"""Local hosted agent-page lookup for CLI requests and file-hook batches."""

from __future__ import annotations

from pathlib import Path
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from sase.sdd.hosted_links import HostedLinkResolver


def valid_agent_url(value: object) -> str | None:
    """Accept a single HTTPS URL, including when replaying a stored batch."""
    if not isinstance(value, str) or not value.startswith("https://"):
        return None
    if not value.isprintable() or re.search(r'[\s\\<>"`{}|]|%(?![\da-fA-F]{2})', value):
        return None
    try:
        parsed = urlsplit(value)
        if not parsed.hostname or parsed.username is not None or not parsed.path:
            return None
        if "%" in parsed.netloc or parsed.netloc.endswith(":") or parsed.port == 0:
            return None
    except ValueError:
        return None
    return value


class AgentUrlLookup:
    """Snapshot each checkout's display registry once per request or batch."""

    def __init__(self) -> None:
        self._resolvers: dict[tuple[Path, str], HostedLinkResolver | None] = {}
        self._urls: dict[tuple[str, str], str | None] = {}

    def resolve(self, name: str | None, *, directory: str) -> str | None:
        """Resolve from the checkout alone, independent of the project display label."""
        if not name or not name.strip() or not directory or not directory.strip():
            return None
        name = name.strip()
        key = (directory, name)
        if key not in self._urls:
            try:
                resolver = self._resolver(directory)
                url = resolver.agent_url(name) if resolver is not None else None
            except Exception:
                # Optional enrichment must never prevent dispatch, even on timeout.
                url = None
            self._urls[key] = valid_agent_url(url)
        return self._urls[key]

    def _resolver(self, directory: str) -> HostedLinkResolver | None:
        from sase.sdd.checkout_anchor import resolve_checkout_anchor
        from sase.sdd.hosted_links import hosted_link_resolver
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        anchor = resolve_checkout_anchor(directory)
        if not anchor.project_name:
            return None
        owner = (anchor.primary_root, anchor.project_name)
        if owner not in self._resolvers:
            # Cache failure too. A failed refresh must not reuse a previous
            # batch's session names on the process-cached resolver.
            self._resolvers[owner] = None
            root, number = workspace_context_for_plan_resolution(anchor.primary_root)
            resolver = hosted_link_resolver(
                resolve_sdd_store(root, number),
                project=anchor.project_name,
                primary_root=anchor.primary_root,
            )
            resolver.snapshot_agent_name_registry()
            self._resolvers[owner] = resolver
        return self._resolvers[owner]
