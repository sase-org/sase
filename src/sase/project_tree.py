"""Gather what this machine knows about each project for the project tree.

The rules (order, loops, stand-ins, problems) belong to ``sase-core``. This
module reads each project's own settings and resolves every address through its
workspace provider.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sase._linked_repo_config_entries import merged_linked_entries_from_config
from sase.config._sources import load_project_config, provider_config
from sase.content_layout import resolve_project_config_read_path
from sase.core.project_lifecycle_wire import ProjectRecordWire, effective_project_name
from sase.core.project_tree_facade import build_project_tree
from sase.project_management import load_local_config, repo_type_from_config
from sase.project_onboarding.configured import observed_origin
from sase.project_onboarding.refs import parse_user_ref
from sase.workspace_provider._hookspec import ParsedRepoRef

_MAX_VISIBILITY_WORKERS = 8


def load_project_tree(
    records: Sequence[ProjectRecordWire], *, check_visibility: bool = True
) -> dict[str, Any]:
    """Return the project tree for *records*, which should be every project.

    Settings come from each project's checkout as it is now, committed or not.
    ``check_visibility=False`` skips the network and leaves every visibility
    ``unknown``.

    Raises:
        ValueError: When the user's own SASE config can't be read.
    """

    config, _ = load_project_config()
    addresses = _Addresses()
    # Enterprise hosts are configured by the user, not by the current directory.
    with provider_config(config):
        repos = [
            _repo(record, addresses)
            for record in records
            if record.is_project and not record.system_managed
        ]
    if check_visibility:
        addresses.check_visibility()
    return build_project_tree(repos)


class _Addresses:
    """Address dicts for the request, and where to probe each one."""

    def __init__(self) -> None:
        self._found: list[dict[str, Any]] = []
        self._urls: dict[str, str] = {}

    def add(self, parsed: ParsedRepoRef, url: str = "") -> dict[str, Any]:
        address = {
            "identity": parsed.identity_key,
            "address": f"{parsed.workflow_type}:{parsed.ref}",
            "name": parsed.name or parsed.display,
            "visibility": "unknown",
        }
        self._found.append(address)
        if url or parsed.web_url:
            self._urls.setdefault(parsed.identity_key, url or parsed.web_url)
        return address

    def check_visibility(self) -> None:
        from sase.bead.attachments.remote_visibility import resolve_remote_visibility

        if not self._urls:
            return
        with ThreadPoolExecutor(max_workers=_MAX_VISIBILITY_WORKERS) as pool:
            answers = dict(
                zip(
                    self._urls,
                    pool.map(resolve_remote_visibility, self._urls.values()),
                    strict=True,
                )
            )
        for address in self._found:
            address["visibility"] = answers.get(address["identity"], "unknown")


def _repo(record: ProjectRecordWire, addresses: _Addresses) -> dict[str, Any]:
    origin, parsed = observed_origin(record)
    config, errors = _own_settings(record.workspace_dir or "")
    repo_type, type_error = repo_type_from_config(config)
    if type_error:
        errors.append(type_error)
    parent = None
    if config.get("parent") is not None:
        parent = _address(config["parent"], "parent", addresses, errors)
    summary = config.get("summary")
    return {
        "key": record.project_name,
        "name": effective_project_name(record),
        "repo": addresses.add(parsed, origin) if parsed else None,
        "repo_type": repo_type,
        "parent": parent,
        "summary": " ".join(summary.split()) if isinstance(summary, str) else "",
        "enabled": record.state == "enabled",
        "linked_children": _linked_children(config, addresses, errors),
        "config_error": "; ".join(errors),
    }


def _own_settings(workspace_dir: str) -> tuple[Mapping[str, Any], list[str]]:
    """Read a project's own config file, without any other config layer."""

    if not workspace_dir:
        return {}, []
    try:
        path = resolve_project_config_read_path(workspace_dir)
    except (OSError, ValueError) as exc:
        return {}, [str(exc)]
    if path is None:
        return {}, []
    loaded = load_local_config(path)
    return loaded.config, [loaded.error] if loaded.error else []


def _address(
    value: Any, setting: str, addresses: _Addresses, errors: list[str]
) -> dict[str, Any] | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{setting} must be a repo address, such as gh:owner/name")
        return None
    try:
        parsed = parse_user_ref(value)
    except Exception as exc:  # A provider plugin can raise anything.
        errors.append(f"{setting}: {exc}")
        return None
    return addresses.add(parsed)


def _linked_children(
    config: Mapping[str, Any], addresses: _Addresses, errors: list[str]
) -> list[dict[str, Any]]:
    children = []
    for entry in merged_linked_entries_from_config(config)[0]:
        name = entry.get("name")
        if entry.get("relation") != "child" or not isinstance(name, str):
            continue
        repo = None
        if entry.get("repo") is not None:
            setting = f"repo of linked repo {name}"
            repo = _address(entry["repo"], setting, addresses, errors)
        children.append({"name": name, "repo": repo})
    return children


__all__ = ["load_project_tree"]
