"""Offline provider observations and the configured-project catalog."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from sase import workspace_provider
from sase.config._sources import load_project_config, provider_config
from sase.core.paths import sase_projects_dir
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import ProjectRecordWire, effective_project_name
from sase.core.project_onboarding_facade import match_configured_projects
from sase.project_onboarding.discovery import read_git_origin_url
from sase.project_onboarding.refs import parse_user_ref
from sase.workspace_provider._hookspec import ParsedRepoRef, RepoProbe


@dataclass(frozen=True)
class ConfiguredProject:
    """A matched row with the provider target and effective repo's provenance."""

    name: str
    repo: str
    source: Path
    parsed: ParsedRepoRef | None
    status: str
    project_key: str
    aliases: tuple[str, ...]
    extra_spellings: tuple[str, ...]
    skipped_aliases: tuple[str, ...]
    message: str
    hint: str

    @property
    def error(self) -> str:
        if self.status in ("invalid", "conflict"):
            return f"{self.message} {self.hint}".strip()
        return ""


def normalized_path(path: str) -> str:
    return str(Path(path).expanduser().resolve()) if path else ""


def observed_origin(record: ProjectRecordWire) -> tuple[str, ParsedRepoRef | None]:
    """Return a project's origin URL, and the repository its provider sees there."""
    origin = read_git_origin_url(normalized_path(record.workspace_dir or ""))
    if not origin:
        return "", None
    try:
        return origin, parse_user_ref(origin, workflow_type=record.vcs_kind)
    except Exception:
        return origin, None


def registration_facts(records: Sequence[ProjectRecordWire]) -> list[dict[str, Any]]:
    """Only observed origins count. A key-derived guess can omit the host."""
    rows = []
    for record in records:
        if record.system_managed or not record.is_project:
            continue
        workspace = normalized_path(record.workspace_dir or "")
        workflow = record.vcs_kind
        origin, parsed = observed_origin(record)
        identity = None
        if origin:
            identity = parsed.identity_key if parsed else ""
            if parsed:
                workflow = parsed.workflow_type
        rows.append(
            {
                "key": record.project_name,
                "name": effective_project_name(record),
                "aliases": list(record.aliases),
                "state": record.state,
                "launchable": record.launchable,
                "workflow_type": workflow,
                "workspace_dir": workspace,
                "origin_identity": identity,
            }
        )
    return rows


def _entry(name: str, spec: Any) -> tuple[dict[str, Any], ParsedRepoRef | None]:
    entry: dict[str, Any] = {"name": name}
    try:
        if not isinstance(spec, dict) or set(spec) - {"repo", "aliases"}:
            raise ValueError(
                "expected a repository reference or a mapping with repo and aliases"
            )
        repo = spec.get("repo")
        if not isinstance(repo, str) or not repo.strip():
            raise ValueError("a non-empty repo is required after merging overlays")
        entry["repo"] = repo
        aliases = spec.get("aliases", [])
        if not isinstance(aliases, list) or not all(
            isinstance(item, str) for item in aliases
        ):
            raise ValueError("aliases must be a list of project tag names")
        entry["aliases"] = aliases
        parsed = parse_user_ref(repo)
        entry["target"] = {
            **asdict(parsed),
            "checkout_dir": normalized_path(parsed.checkout_dir),
        }
    except Exception as exc:
        entry["parse_error"] = str(exc) or type(exc).__name__
        return entry, None
    return entry, parsed


def load_configured_projects(
    records: Sequence[ProjectRecordWire] | None = None,
    *,
    snapshot: tuple[dict[str, Any], dict[str, Path]] | None = None,
) -> list[ConfiguredProject]:
    """Match user declarations with local facts, without probing any remote."""
    return load_configured_catalog(records, snapshot=snapshot).projects


@dataclass(frozen=True)
class _ConfiguredCatalog:
    """Matched projects and the exact inputs for the automatic-add check."""

    projects: list[ConfiguredProject]
    entries: list[dict[str, Any]]
    records: list[dict[str, Any]]


def load_configured_catalog(
    records: Sequence[ProjectRecordWire] | None = None,
    *,
    snapshot: tuple[dict[str, Any], dict[str, Path]] | None = None,
) -> _ConfiguredCatalog:
    config, sources = snapshot if snapshot is not None else load_project_config()
    specs = config.get("projects")
    if not specs:
        return _ConfiguredCatalog([], [], [])
    if records is None:
        records = list_project_records(sase_projects_dir(), ("enabled", "disabled"))
    with provider_config(config):
        entries = [_entry(str(name), spec) for name, spec in specs.items()]
        facts = registration_facts(records)
        declarations = [item[0] for item in entries]
        rows = match_configured_projects(declarations, facts)
    projects = []
    for (entry, parsed), row in zip(entries, rows, strict=True):
        index = row["record_index"]
        if parsed and index is not None and facts[index]["launchable"]:
            parsed = replace(parsed, checkout_dir=facts[index]["workspace_dir"])
        projects.append(
            ConfiguredProject(
                name=row["name"],
                repo=entry.get("repo", ""),
                source=sources[row["name"]],
                parsed=parsed,
                status=row["status"],
                project_key=row["project_key"],
                aliases=tuple(row["aliases"]),
                extra_spellings=tuple(row["extra_spellings"]),
                skipped_aliases=tuple(row["skipped_aliases"]),
                message=row["message"],
                hint=row["hint"],
            )
        )
    return _ConfiguredCatalog(projects, declarations, facts)


def configured_by_name(
    projects: Sequence[ConfiguredProject], text: str
) -> ConfiguredProject | None:
    name = text.removeprefix("+").casefold()
    for project in projects:
        if project.name.casefold() == name:
            return project
    return next(
        (
            project
            for project in projects
            if any(a.casefold() == name for a in project.aliases)
        ),
        None,
    )


def configured_by_target(
    projects: Sequence[ConfiguredProject], target: Mapping[str, Any]
) -> ConfiguredProject | None:
    return next(
        (
            project
            for project in projects
            if project.parsed
            and project.parsed.workflow_type == target.get("workflow_type")
            and project.parsed.identity_key == target.get("identity_key")
        ),
        None,
    )


@contextmanager
def onboarding_provider_context(target: Mapping[str, Any]) -> Iterator[None]:
    """Keep provider hooks on the same host from check through checkout."""
    if not target.get("configured"):
        yield
        return
    config, _ = load_project_config()
    with provider_config(config):
        parsed = parse_user_ref(
            str(target["ref"]), workflow_type=str(target["workflow_type"])
        )
        if parsed.identity_key != target["identity_key"]:
            raise ValueError("Configured repository changed. Review the project again.")
        yield


@dataclass(frozen=True)
class AddRepoResolver:
    """Preload the wizard's user context once, outside the keystroke path."""

    projects: tuple[ConfiguredProject, ...] = ()
    config: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls) -> AddRepoResolver:
        snapshot = load_project_config()
        return cls(tuple(load_configured_projects(snapshot=snapshot)), snapshot[0])

    def _configured_ref(self, workflow_type: str, ref: str) -> ParsedRepoRef | None:
        if self.projects:
            with provider_config(self.config):
                parsed = workspace_provider.parse_repo_ref(workflow_type, ref)
            if parsed and configured_by_target(self.projects, vars(parsed)):
                return parsed
        return None

    def parse(self, workflow_type: str, ref: str) -> ParsedRepoRef | None:
        return self._configured_ref(
            workflow_type, ref
        ) or workspace_provider.parse_repo_ref(workflow_type, ref)

    def probe(self, workflow_type: str, ref: str) -> RepoProbe | None:
        if self._configured_ref(workflow_type, ref):
            with provider_config(self.config):
                return workspace_provider.probe_repo(workflow_type, ref)
        return workspace_provider.probe_repo(workflow_type, ref)
