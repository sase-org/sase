"""Handler for ``sase project add`` and its durable operation contract."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import subprocess
import sys
from typing import Any

from sase import workspace_provider
from sase.config._sources import load_project_config, provider_config
from sase.project_onboarding.configured import (
    configured_by_name,
    configured_by_target,
    load_configured_projects,
    onboarding_provider_context,
)
from sase.workspace_provider._hookspec import ParsedRepoRef
from sase.ops.cli import emit_operation_result, load_request, resolve_request_path
from sase.ops.errors import OperationIOError
from sase.ops.names import PROJECT_ADD, PROJECT_CREATE
from sase.project_onboarding.apply import apply_plan
from sase.project_onboarding.creation import (
    creation_form_has_field,
    parse_create_ref,
    parse_option_item,
)
from sase.project_onboarding.events import emit_event
from sase.project_onboarding.human_only import (
    HUMAN_ONLY_CREATE_MESSAGE,
    detect_actor,
)
from sase.project_onboarding.planning import build_plan_document
from sase.project_onboarding.refs import UserRefError, parse_user_ref
from sase.project_onboarding.render import (
    print_apply_event,
    print_plan_document,
    render_plan_json,
)


def handle_add(args: argparse.Namespace) -> int:
    """Preview or execute registration of an existing repository."""

    return _handle_onboard(args, mode="add", operation=PROJECT_ADD)


def handle_create(args: argparse.Namespace) -> int:
    """Preview or execute remote repository creation and registration."""

    return _handle_onboard(args, mode="create", operation=PROJECT_CREATE)


def _handle_onboard(args: argparse.Namespace, *, mode: str, operation: str) -> int:
    """Preview or apply one add/create onboarding plan."""

    try:
        request = _request_from_args(args, mode=mode, operation=operation)
        document = build_plan_document(request)
    except OperationIOError as exc:
        message = str(exc)
        _print_error(message)
        if not bool(getattr(args, "check", False)):
            _store_terminal_result(
                args, _result("failed", message), success=False, operation=operation
            )
        return 1
    except (UserRefError, ValueError) as exc:
        message = str(exc)
        _print_error(message)
        if not bool(getattr(args, "check", False)):
            _store_terminal_result(
                args, _result("failed", message), success=False, operation=operation
            )
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI surfaces provider/planner errors
        message = f"could not plan project onboarding: {exc}"
        _print_error(message)
        if not bool(getattr(args, "check", False)):
            _store_terminal_result(
                args, _result("failed", message), success=False, operation=operation
            )
        return 1

    blocked = str(document.get("status") or "") == "blocked" or bool(
        document.get("blockers")
    )
    human_only = _has_human_only_blocker(document)

    if bool(getattr(args, "check", False)):
        if bool(getattr(args, "json", False)):
            print(render_plan_json(document))
        else:
            print_plan_document(document)
        return 1 if blocked else 0

    json_output = bool(getattr(args, "json", False))
    yes = bool(getattr(args, "yes", False))
    is_tty = _interactive_terminal()
    if blocked:
        event = _result(
            "blocked",
            _blocker_message(document),
            key=_project_key(document),
            name=_project_name(document),
        )
        if json_output:
            emit_event({"event": "plan", "plan": document})
            emit_event(event)
        else:
            print_plan_document(document)
            _print_error(str(event["message"]))
        _store_terminal_result(args, event, success=False, operation=operation)
        return 2 if human_only else 1

    if not yes:
        if not json_output:
            print_plan_document(document)
        elif is_tty:
            print_plan_document(document, file=sys.stderr)

        if not is_tty:
            message = "Not applying without a terminal; re-run with --yes."
            if json_output:
                emit_event({"event": "plan", "plan": document})
                emit_event(
                    _result(
                        "blocked",
                        message,
                        key=_project_key(document),
                        name=_project_name(document),
                    )
                )
            else:
                _print_error(message)
            event = _result(
                "blocked",
                message,
                key=_project_key(document),
                name=_project_name(document),
            )
            _store_terminal_result(args, event, success=False, operation=operation)
            return 1

        try:
            answer = input("Apply? [y/N] ").strip().casefold()
        except (EOFError, OSError):
            answer = ""
        if answer not in {"y", "yes"}:
            message = (
                "Project registration was declined; no onboarding effects were applied."
            )
            event = _result(
                "blocked",
                message,
                key=_project_key(document),
                name=_project_name(document),
            )
            if json_output:
                emit_event({"event": "plan", "plan": document})
                emit_event(event)
            else:
                print_apply_event(event)
            _store_terminal_result(args, event, success=False, operation=operation)
            return 1

    plan_already_shown = not yes

    def send(event: Mapping[str, Any]) -> None:
        normalized = dict(event)
        if json_output:
            emit_event(normalized)
        elif normalized.get("event") == "plan":
            if not plan_already_shown:
                plan = normalized.get("plan")
                if isinstance(plan, dict):
                    print_plan_document(plan)
        else:
            print_apply_event(normalized)

    result = apply_plan(request, emit=send, plan=document)
    final_event = dict(result)
    if (
        not json_output
        and is_tty
        and final_event.get("status") == "ok"
        and final_event.get("next_argv")
    ):
        final_event = _offer_init(final_event)
        if final_event.get("init_pending") is False and result.get("init_pending"):
            try:
                from sase.project_onboarding.journal import set_journal_status

                raw_target: Any = request.get("target")
                target_map: Mapping[str, Any] = (
                    raw_target if isinstance(raw_target, Mapping) else {}
                )
                identity_key = str(target_map.get("identity_key") or "")
                project: Any = final_event.get("project")
                project_map: Mapping[str, Any] = (
                    project if isinstance(project, Mapping) else {}
                )
                if identity_key:
                    set_journal_status(
                        identity_key,
                        "complete",
                        display=str(target_map.get("display") or ""),
                        project_key=str(project_map.get("key") or ""),
                        init_pending=False,
                    )
            except Exception:
                pass
    success = final_event.get("status") == "ok"
    result_written = _store_terminal_result(
        args, final_event, success=success, operation=operation
    )
    if not success and final_event.get("status") == "partial" and not json_output:
        print_apply_event(final_event)
    if not result_written:
        return 1
    if success:
        if mode == "add" and not json_output:
            target = request.get("target") or {}
            name = _project_name(final_event)
            if name and not target.get("configured") and target.get("ref"):
                print(
                    "To have it on every machine, add to projects in sase.yml:  "
                    f"{name}: {target['workflow_type']}:{target['ref']}"
                )
        return 0
    return 1


def _request_from_args(
    args: argparse.Namespace,
    *,
    mode: str = "add",
    operation: str = PROJECT_ADD,
) -> dict[str, Any]:
    """Build intent from argv and verify a durable sidecar against that intent."""

    actor = detect_actor(stderr=sys.stderr)
    raw_ref = str(getattr(args, "ref", ""))
    requested = _requested_for_args(args)
    durable_path = resolve_request_path(args, operation=operation)
    if mode == "add":
        target = _add_target(
            raw_ref,
            requested,
            reviewed_identity=getattr(args, "reviewed_identity", None),
            durable=durable_path is not None,
        )
    else:
        target = _target_for_ref(raw_ref, mode=mode)
    cli_request: dict[str, Any] = {
        "mode": mode,
        "actor": actor,
        "target": target,
        "requested": requested,
    }
    if mode == "create":
        options = _options_from_args(args)
        cli_request["options"] = options
        visibility = str(options.get("visibility") or "")
        if not visibility and creation_form_has_field(
            str(target.get("workflow_type") or ""),
            str(target.get("owner") or ""),
            "visibility",
        ):
            visibility = "private"
        cli_request["creation"] = {
            "visibility": visibility,
            "summary": [],
        }
    if durable_path is None:
        return cli_request

    durable = load_request(operation, args, required=True)
    payload = durable.payload
    if not isinstance(payload, Mapping):
        raise OperationIOError(
            "invalid", f"{operation} request payload must be an object"
        )
    source = payload.get("request", payload)
    if not isinstance(source, Mapping):
        raise OperationIOError(
            "invalid", f"{operation} request must contain an intent object"
        )
    sidecar_mode = str(source.get("mode") or "add")
    sidecar_target = source.get("target")
    sidecar_requested = source.get("requested")
    if not isinstance(sidecar_target, Mapping) or not isinstance(
        sidecar_requested, Mapping
    ):
        raise OperationIOError(
            "invalid", f"{operation} request is missing target or requested intent"
        )

    sidecar_ref = str(sidecar_target.get("ref") or "")
    sidecar_workflow = str(sidecar_target.get("workflow_type") or "") or None
    try:
        with onboarding_provider_context(target):
            sidecar_parsed = (
                parse_create_ref(sidecar_ref)
                if mode == "create"
                else parse_user_ref(sidecar_ref, workflow_type=sidecar_workflow)
            )
    except (UserRefError, ValueError) as exc:
        raise OperationIOError(
            "invalid", f"invalid target in {operation} request: {exc}"
        ) from exc
    if (
        sidecar_mode != mode
        or sidecar_parsed.workflow_type != target["workflow_type"]
        or sidecar_parsed.identity_key != target["identity_key"]
        or (
            sidecar_target.get("identity_key")
            and sidecar_target["identity_key"] != target["identity_key"]
        )
        or sidecar_parsed.ref != target["ref"]
    ):
        raise OperationIOError(
            "mismatch",
            f"{operation} request target does not match the repository in argv",
        )

    normalized_requested = {
        "name": str(sidecar_requested.get("name") or ""),
        "aliases": [str(item) for item in list(sidecar_requested.get("aliases") or [])],
        "setup": str(sidecar_requested.get("setup") or "auto"),
        "make_current": bool(sidecar_requested.get("make_current")),
    }
    if normalized_requested != requested:
        raise OperationIOError(
            "mismatch",
            f"{operation} request options do not match the reviewed options in argv",
        )
    if mode == "create":
        sidecar_options = source.get("options")
        normalized_options = (
            {str(key): str(value) for key, value in dict(sidecar_options).items()}
            if isinstance(sidecar_options, Mapping)
            else {}
        )
        if normalized_options != cli_request["options"]:
            raise OperationIOError(
                "mismatch",
                f"{operation} request options do not match the reviewed options in argv",
            )

    return cli_request


def _add_target(
    raw_ref: str,
    requested: dict[str, Any],
    *,
    reviewed_identity: str | None,
    durable: bool,
) -> dict[str, Any]:
    snapshot = load_project_config()
    projects = load_configured_projects(snapshot=snapshot)
    project = configured_by_name(projects, raw_ref.strip())
    if project is None and raw_ref.strip().startswith("+"):
        raise UserRefError(f"Unknown configured project {raw_ref!r}")
    with provider_config(snapshot[0]):
        if project is None and projects:
            try:
                parsed = parse_user_ref(raw_ref)
            except UserRefError:
                pass
            else:
                project = configured_by_target(projects, vars(parsed))
        if reviewed_identity is not None and (
            not project
            or not project.parsed
            or project.parsed.identity_key != reviewed_identity
        ):
            raise UserRefError(
                "Configured repository changed. Review the project again."
            )
        if project is not None:
            if project.error or not project.parsed:
                raise UserRefError(project.error)
            if reviewed_identity is None and not durable:
                requested["name"] = requested["name"] or project.name
                requested["aliases"] = requested["aliases"] or list(project.aliases)
            return {**_target_for_parsed(project.parsed), "configured": True}
    return _target_for_ref(raw_ref)


def _target_for_ref(raw_ref: str, *, mode: str = "add") -> dict[str, Any]:
    parsed = parse_create_ref(raw_ref) if mode == "create" else parse_user_ref(raw_ref)
    return _target_for_parsed(parsed)


def _target_for_parsed(parsed: ParsedRepoRef) -> dict[str, Any]:
    metadata = next(
        (
            item
            for item in workspace_provider.get_all_workflow_metadata()
            if item.workflow_type == parsed.workflow_type
        ),
        None,
    )
    try:
        provider_display = workspace_provider.get_display_name(parsed.workflow_type)
    except Exception:
        provider_display = parsed.workflow_type
    return {
        "workflow_type": parsed.workflow_type,
        "provider_display": str(provider_display or parsed.workflow_type),
        "storage_policy": str(getattr(metadata, "sdd_storage_policy", "") or ""),
        "ref": parsed.ref,
        "identity_key": parsed.identity_key,
        "display": parsed.display,
        "host": parsed.host,
        "owner": parsed.owner,
        "name": parsed.name,
        "web_url": parsed.web_url,
        "checkout_dir": parsed.checkout_dir,
        "project_key_base": parsed.project_key_base,
        "project_name_base": parsed.project_name_base,
    }


def _requested_for_args(args: argparse.Namespace) -> dict[str, Any]:
    if bool(getattr(args, "setup", False)):
        setup = "on"
    elif bool(getattr(args, "no_setup", False)):
        setup = "off"
    else:
        setup = "auto"
    return {
        "name": str(getattr(args, "name", None) or ""),
        "aliases": [str(alias) for alias in list(getattr(args, "alias", []) or [])],
        "setup": setup,
        "make_current": bool(getattr(args, "make_current", False)),
    }


def _options_from_args(args: argparse.Namespace) -> dict[str, str]:
    options: dict[str, str] = {}
    for item in list(getattr(args, "option", []) or []):
        key, value = parse_option_item(str(item))
        options[key] = value
    description = str(getattr(args, "description", None) or "")
    if description:
        options["description"] = description
    visibility = str(getattr(args, "visibility", None) or "")
    if visibility:
        options["visibility"] = visibility
    return options


def _offer_init(result: dict[str, Any]) -> dict[str, Any]:
    argv_value = result.get("next_argv")
    argv = [str(item) for item in argv_value] if isinstance(argv_value, list) else []
    if not argv:
        updated = dict(result)
        updated["init_pending"] = False
        return updated
    try:
        answer = input(f"Run {' '.join(argv)} now? [Y/n] ").strip().casefold()
    except (EOFError, OSError):
        answer = "n"
    if answer in {"n", "no"}:
        updated = dict(result)
        updated["status"] = "partial"
        updated["init_pending"] = True
        updated["message"] = (
            str(result.get("message") or "Project registration completed")
            + f"; initialization was declined. Run `{' '.join(argv)}` to retry."
        )
        return updated
    try:
        returncode = subprocess.run(argv, check=False).returncode
    except OSError as exc:
        detail = str(exc)
    else:
        if returncode == 0:
            updated = dict(result)
            updated["next_argv"] = []
            updated["init_pending"] = False
            updated["message"] = (
                str(result.get("message") or "Project is ready") + "; initialized"
            )
            return updated
        detail = f"sase init exited with status {returncode}"
    updated = dict(result)
    updated["status"] = "partial"
    updated["init_pending"] = True
    updated["message"] = (
        str(result.get("message") or "Project registration completed")
        + f"; initialization failed ({detail}). Run `{' '.join(argv)}` to retry."
    )
    return updated


def _store_terminal_result(
    args: argparse.Namespace,
    event: dict[str, Any],
    *,
    success: bool,
    operation: str = PROJECT_ADD,
) -> bool:
    message = str(event.get("message") or "")
    try:
        emit_operation_result(
            operation=operation,
            success=success,
            message=message,
            error=None if success else message,
            payload=event,
            args=args,
        )
        return True
    except Exception as exc:  # result IO failure must remain visible
        _print_error(f"could not write {operation} result: {exc}")
        return False


def _result(
    status: str,
    message: str,
    *,
    key: str = "",
    name: str = "",
) -> dict[str, Any]:
    return {
        "event": "result",
        "status": status,
        "project": {"key": key, "name": name},
        "next_argv": [],
        "message": message,
        "init_pending": False,
    }


def _project_key(document: Mapping[str, Any]) -> str:
    project = document.get("project")
    return str(project.get("key") or "") if isinstance(project, Mapping) else ""


def _project_name(document: Mapping[str, Any]) -> str:
    project = document.get("project")
    return str(project.get("name") or "") if isinstance(project, Mapping) else ""


def _has_human_only_blocker(document: Mapping[str, Any]) -> bool:
    blockers = document.get("blockers")
    return isinstance(blockers, list) and any(
        isinstance(blocker, Mapping) and blocker.get("code") == "human_only"
        for blocker in blockers
    )


def _blocker_message(document: Mapping[str, Any]) -> str:
    if str(document.get("mode") or "") == "create" and _has_human_only_blocker(
        document
    ):
        return HUMAN_ONLY_CREATE_MESSAGE
    blockers = document.get("blockers")
    messages = []
    if isinstance(blockers, list):
        for blocker in blockers:
            if isinstance(blocker, Mapping):
                detail = str(blocker.get("message") or blocker.get("detail") or "")
                if detail:
                    messages.append(detail)
    return "; ".join(messages) or "project onboarding is blocked"


def _interactive_terminal() -> bool:
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def _print_error(message: str) -> None:
    print(message, file=sys.stderr)


__all__ = ["handle_add", "handle_create"]
