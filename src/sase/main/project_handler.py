"""Handler implementation for the ``sase project`` CLI subcommand."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING

from sase.core.project_lifecycle_wire import (
    effective_project_name,
    is_disabled_project_lifecycle_state,
)
from sase.project_aliases import set_project_aliases_locked
from sase.project_onboarding.configured import (
    ConfiguredProject,
    configured_by_name,
    load_configured_projects,
)

from .project_handler_alias import handle_alias
from .project_handler_current import handle_current, handle_set_current
from .project_handler_onboarding import handle_suggest
from .project_handler_lifecycle import (
    ProjectLifecycleBlockedError,
    ProjectLifecycleError,
    ProjectLifecycleNotFoundError,
    delete_project_locked,
    get_project_record,
    list_projects_for_state_filter,
    set_project_state_locked,
)
from .project_handler_render import (
    print_record_detail,
    print_records_table,
    record_to_json_dict,
)

if TYPE_CHECKING:
    from .project_handler_tree import TreePlace

__all__ = [
    "ProjectLifecycleBlockedError",
    "ProjectLifecycleError",
    "ProjectLifecycleNotFoundError",
    "delete_project_locked",
    "handle_project_command",
    "set_project_aliases_locked",
    "set_project_state_locked",
]


def _canonical_among(records: list) -> tuple[str, ...] | None:
    """Return the D6 canonical accent set for *records* (fail-open)."""
    try:
        from sase.main.project_handler_render import among_for_records

        return among_for_records(records)
    except Exception:
        return None


def _all_projects_among() -> tuple[str, ...] | None:
    """Return the canonical accent set across all projects (fail-open)."""
    try:
        records = list_projects_for_state_filter("all")
    except Exception:
        return None
    return _canonical_among(records)


def _missing_projects() -> list[ConfiguredProject]:
    return sorted(
        (p for p in load_configured_projects() if p.status == "not_set_up"),
        key=lambda p: p.name.casefold(),
    )


def _show_missing(project: ConfiguredProject, *, as_json: bool) -> None:
    argv = ["sase", "project", "add", project.name]
    if as_json:
        print(
            json.dumps(
                {
                    "tag": f"+{project.name}",
                    "name": project.name,
                    "repo": project.repo,
                    "state": project.status,
                    "aliases": list(project.aliases),
                    "config_file": str(project.source),
                    "next_argv": argv,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return
    print(f"+{project.name} (not set up here)")
    print(f"Repository: {project.repo}")
    print(f"Aliases: {', '.join(project.aliases) or '-'}")
    print(f"Config: {project.source}")
    print(f"Run `{' '.join(argv)}` to set it up.")


def _handle_list(args: argparse.Namespace) -> int:
    state_filter = str(args.state)
    try:
        if state_filter == "not-set-up":
            projects = _missing_projects()
            if args.json:
                print(
                    json.dumps(
                        [{"tag": f"+{p.name}", "repo": p.repo} for p in projects],
                        indent=2,
                    )
                )
            elif projects:
                for project in projects:
                    print(f"+{project.name}  {project.repo}")
            else:
                print("No configured projects need setup.")
            return 0
        records = list_projects_for_state_filter(state_filter)
    except (ValueError, ProjectLifecycleError, ImportError, AttributeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    among = _canonical_among(records)
    if args.json:
        print(
            json.dumps(
                [record_to_json_dict(record, among=among) for record in records],
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print_records_table(records, state_filter, among=among)
        try:
            missing = _missing_projects()
        except (OSError, ValueError) as exc:
            print(f"Could not load configured projects: {exc}", file=sys.stderr)
        else:
            if missing:
                print(
                    "\nNot set up here yet: " + " ".join(f"+{p.name}" for p in missing)
                )
                print(
                    "The first launch sets a project up, or run `sase project add NAME`."
                )
    return 0


def _tree_place(project_key: str) -> TreePlace | None:
    """Return where a project sits in the tree, without probing the network."""
    try:
        from sase.project_tree import load_project_tree

        from .project_handler_tree import tree_place

        tree = load_project_tree(
            list_projects_for_state_filter("all"), check_visibility=False
        )
        return tree_place(tree, project_key)
    except Exception:
        return None


def _handle_show(args: argparse.Namespace) -> int:
    name = str(args.project)
    try:
        configured = configured_by_name(load_configured_projects(), name)
    except (OSError, ValueError):
        configured = None
    if configured:
        if configured.error:
            print(configured.error, file=sys.stderr)
            return 1
        if configured.status == "not_set_up":
            _show_missing(configured, as_json=args.json)
            return 0
        name = configured.project_key
    try:
        record = get_project_record(name)
    except (ProjectLifecycleError, ImportError, AttributeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    among = _all_projects_among()
    try:
        from sase.project_onboarding.init_pending import is_project_init_pending

        pending = is_project_init_pending(
            record.project_name, str(record.workspace_dir or "")
        )
    except Exception:
        pending = False
    place = _tree_place(record.project_name)
    if args.json:
        print(
            json.dumps(
                {
                    **record_to_json_dict(record, among=among, init_pending=pending),
                    **(place.to_json_dict() if place else {}),
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print_record_detail(
            record,
            among=among,
            init_pending=pending,
            tree_lines=place.lines() if place else (),
        )
    return 0


def _set_and_print(args: argparse.Namespace, state: str) -> int:
    try:
        record = set_project_state_locked(
            str(args.project),
            state,
            force=bool(args.force),
        )
    except (ProjectLifecycleError, ImportError, AttributeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    display = effective_project_name(record)
    print(f"Project '{display}' state is now {record.state}.")
    if is_disabled_project_lifecycle_state(record.state):
        print(f"Run 'sase project enable {display}' before launching new work.")
    return 0


def _handle_set_state(args: argparse.Namespace) -> int:
    return _set_and_print(args, str(args.state))


def _handle_enable(args: argparse.Namespace) -> int:
    return _set_and_print(args, "enabled")


def _handle_disable(args: argparse.Namespace) -> int:
    return _set_and_print(args, "disabled")


def _handle_activate(args: argparse.Namespace) -> int:
    return _handle_enable(args)


def _handle_deactivate(args: argparse.Namespace) -> int:
    return _handle_disable(args)


def _handle_archive(args: argparse.Namespace) -> int:
    return _handle_disable(args)


def _handle_close(args: argparse.Namespace) -> int:
    return _handle_disable(args)


def handle_add(args: argparse.Namespace) -> int:
    """Load the add workflow only when the CLI command is invoked."""
    from .project_handler_add import handle_add as handle_add_impl

    return handle_add_impl(args)


def handle_create(args: argparse.Namespace) -> int:
    """Load the create workflow only when the CLI command is invoked."""
    from .project_handler_add import handle_create as handle_create_impl

    return handle_create_impl(args)


def _handle_tree(args: argparse.Namespace) -> int:
    """Load the tree view only when the CLI command is invoked."""
    from .project_handler_tree import handle_tree

    return handle_tree(args)


_HANDLERS = {
    "add": handle_add,
    "create": handle_create,
    "activate": _handle_activate,
    "alias": handle_alias,
    "archive": _handle_archive,
    "close": _handle_close,
    "current": handle_current,
    "deactivate": _handle_deactivate,
    "disable": _handle_disable,
    "enable": _handle_enable,
    "list": _handle_list,
    "set-current": handle_set_current,
    "set-state": _handle_set_state,
    "show": _handle_show,
    "suggest": handle_suggest,
    "tree": _handle_tree,
}


def _strip_tag_prefix(args: argparse.Namespace) -> None:
    """Accept a ``+<project>`` tag spelling for the project argument.

    Strips one leading ``+`` so ``sase project show +sase`` resolves like
    ``sase project show sase``. Alias *values* are never stripped.
    """

    project = getattr(args, "project", None)
    if isinstance(project, str) and project.startswith("+"):
        args.project = project[1:]


def handle_project_command(args: argparse.Namespace) -> None:
    """Dispatch a parsed ``sase project ...`` command to its handler."""
    _strip_tag_prefix(args)
    sub = getattr(args, "project_subcommand", None)
    handler = _HANDLERS.get(sub) if isinstance(sub, str) else None
    if handler is None:
        print(
            "Usage: sase project "
            "{add,alias,create,current,disable,enable,list,set-current,set-state,"
            "show,suggest,tree}",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(handler(args))
