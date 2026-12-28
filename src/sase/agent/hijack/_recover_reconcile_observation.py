"""Read-only evidence gathering for keep-work recovery reconciliation."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.agent.hijack.core import hijack_recovery_reconcile_wire_schema_version
from sase.agent.hijack.recover_common import (
    RecoveryDeps,
    RecoveryRefusal,
    clean_string,
    record_pid,
    record_workspace_num,
)

#: A resolving record younger than this is never repaired. Matches the
#: Rust default ``min_age_seconds`` in ``reconcile.rs``.
RECONCILE_MIN_AGE_SECONDS = 60.0

#: After this bound a personal recovery that never dispatched returns
#: to held (Rust ``dispatch_timeout``). Reboot holds keep the request.
#: Longer than
#: :data:`RECONCILE_MIN_AGE_SECONDS` so a live admission still has time
#: to land.
DISPATCH_WATCHDOG_SECONDS = 300.0


@dataclass
class ReconcileDeps:
    """Injectable seams for reconciliation observation."""

    is_process_running: Callable[[int], bool] | None = None
    process_identity_token: Callable[[int], str | None] | None = None
    observe_admission: Callable[[str], Mapping[str, Any]] | None = None
    load_successor_artifacts: Callable[[Mapping[str, Any]], str | None] | None = None
    load_workspace_claims: Callable[[str], list[Any]] | None = None
    now_unix: Callable[[], float] | None = None


def gather_reconcile_facts(
    record: Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None = None,
) -> dict[str, Any]:
    """Build the ``AgentHijackReconcileFactsWire`` for *record*."""
    import time

    seams = _as_reconcile_seams(deps)
    now = seams.now_unix() if seams.now_unix is not None else time.time()
    age = _resolving_age_seconds(record, now_unix=now)
    resolver = _observe_resolver(record, seams=seams)
    successor = _observe_successor(record, seams=seams)
    return {
        "schema_version": hijack_recovery_reconcile_wire_schema_version(),
        "now_unix": float(now),
        "resolving_age_seconds": float(age),
        "min_age_seconds": float(RECONCILE_MIN_AGE_SECONDS),
        "dispatch_bound_seconds": float(DISPATCH_WATCHDOG_SECONDS),
        "resolver": resolver,
        "successor": successor,
    }


def _as_reconcile_seams(
    deps: ReconcileDeps | RecoveryDeps | None,
) -> ReconcileDeps:
    if deps is None or isinstance(deps, ReconcileDeps):
        return deps or ReconcileDeps()
    token_fn = getattr(deps, "process_identity_token", None)
    observe = getattr(deps, "observe_admission", None)
    return ReconcileDeps(
        process_identity_token=token_fn,
        observe_admission=observe,
    )


def _resolving_age_seconds(record: Mapping[str, Any], *, now_unix: float) -> float:
    from sase.core.time import parse_local

    for key in ("updated_at", "hijacked_at"):
        raw = clean_string(record.get(key))
        if not raw:
            continue
        try:
            parsed = parse_local(raw)
        except Exception:
            continue
        if parsed is None:
            continue
        try:
            return max(0.0, float(now_unix) - parsed.timestamp())
        except Exception:
            continue
    return 0.0


def _observe_resolver(
    record: Mapping[str, Any], *, seams: ReconcileDeps
) -> dict[str, Any]:
    pid = record_pid(record.get("resolver_pid"))
    recorded_token = clean_string(record.get("resolver_process_identity_token"))
    if pid is None:
        return {
            "pid_live": False,
            "identity_matches": False,
            "observed_pid": None,
            "observed_identity_token": None,
        }
    pid_live = _pid_live(pid, seams=seams)
    observed_token: str | None = None
    if seams.process_identity_token is not None:
        try:
            observed_token = seams.process_identity_token(pid)
        except Exception:
            observed_token = None
    else:
        observed_token = _process_identity_token(pid)
    if not observed_token:
        observed_token = None
    identity_matches = bool(
        pid_live and recorded_token and observed_token == recorded_token
    )
    return {
        "pid_live": bool(pid_live),
        "identity_matches": bool(identity_matches),
        "observed_pid": int(pid),
        "observed_identity_token": observed_token,
    }


def _observe_successor(
    record: Mapping[str, Any], *, seams: ReconcileDeps
) -> dict[str, Any]:
    recorded_launch = clean_string(record.get("launch_identity"))
    recorded_request = clean_string(record.get("admission_request_id"))
    recorded_identity = clean_string(record.get("admission_identity"))
    reserved_name = clean_string(record.get("reserved_successor_name"))
    expected_workspace = record_workspace_num(record)
    expected_dir = clean_string(record.get("workspace_dir"))
    artifacts_dir = successor_artifacts_dir(record, deps=seams)
    admission = _observe_admission(recorded_request, seams=seams)
    ack = _read_ack(artifacts_dir)
    meta = _read_meta(artifacts_dir)
    observed_launch = clean_string((ack or {}).get("launch_identity"))
    observed_request = clean_string(admission.get("request_id")) if admission else None
    observed_identity = (
        clean_string(admission.get("dispatch_fingerprint"))
        or clean_string(admission.get("identity"))
        if admission
        else None
    )
    if observed_request is None:
        observed_request = (
            clean_string(admission.get("request_id")) if admission else None
        )
    observed_pid = record_pid((meta or {}).get("pid"))
    observed_token = clean_string((meta or {}).get("process_identity"))
    observed_name = clean_string((meta or {}).get("name")) or clean_string(
        (ack or {}).get("successor_name")
    )
    observed_dir = clean_string((meta or {}).get("artifacts_dir")) or artifacts_dir
    workspace_num = _meta_workspace_num(meta, ack)
    workspace_dir = clean_string((ack or {}).get("workspace_dir"))
    lineage = _lineage_payload((ack or {}).get("lineage"))
    expected_lineage = _expected_lineage(record)
    launch_matches = bool(
        recorded_launch and observed_launch and observed_launch == recorded_launch
    )
    workspace_matches = bool(
        expected_workspace is not None
        and workspace_num == expected_workspace
        and expected_dir
        and workspace_dir
        and _same_path(workspace_dir, expected_dir)
    )
    lineage_matches = bool(expected_lineage and lineage == expected_lineage)
    inheritance_ack = bool(record.get("inheritance_acknowledged", False)) or bool(
        (ack or {}).get("baseline_inherited")
    )
    from sase.agent.hijack.core import agent_hijack_provenance

    if agent_hijack_provenance(record)["held_by"] == "reboot":
        # Use independent observations for takeover, never fill missing
        # admission facts from the reservation itself.
        from sase.agent.hijack._recover_confirm_flow import (
            ack_inheritance_matches,
            ack_target_matches,
            terminal_launched_request,
            valid_ack_schema,
        )
        from sase.agent.hijack.recover_common import predecessor_concrete_target

        expected_lineage.update(
            from_rung=predecessor_concrete_target(record) or "unknown",
            to_rung=str(record.get("concrete_target_model") or ""),
        )
        if (
            admission
            and admission.get("state") == "missing"
            and (
                record.get("launch_stage") not in (None, "prepared")
                or record.get("successor_pid")
                or record.get("successor_artifacts_dir")
            )
        ):
            # A lost journal cannot disprove a dispatch already observed.
            admission = {**admission, "state": "uncertain"}
        lineage_matches = lineage == expected_lineage
        predecessor = _read_meta(clean_string(record.get("artifacts_dir")))
        inheritance_ack = bool(
            ack
            and valid_ack_schema(ack)
            and ack.get("successor_name") == observed_name
            and observed_pid
            and observed_token
            and record.get("successor_pid") in (None, observed_pid)
            and record.get("successor_process_identity_token") in (None, observed_token)
            and ack.get("process_token") == observed_token
            and ack.get("project") == Path(str(record.get("project_file"))).parent.name
            and ack.get("workspace_num") == expected_workspace
            and ack_target_matches(ack, str(record.get("concrete_target_model") or ""))
            and predecessor
            and ack_inheritance_matches(ack, predecessor)
            and admission
            and recorded_request
            and recorded_identity
            and terminal_launched_request(
                admission,
                request_id=recorded_request,
                admission_identity=recorded_identity,
            )
        )
    kind = _successor_kind(
        record=record,
        admission=admission,
        ack=ack,
        meta=meta,
        artifacts_dir=artifacts_dir,
        recorded_launch=recorded_launch,
        recorded_request=recorded_request,
        seams=seams,
    )
    # ``name_only`` means the observer found a bare name without launch or
    # process identity. An absent or proven-not-dispatched observation means
    # nothing was observed beyond the reservation itself.
    name_only = bool(
        kind not in {"absent", "queued", "not_dispatched"}
        and (observed_name or reserved_name)
        and not observed_launch
        and observed_pid is None
        and not observed_token
        and not launch_matches
    )
    return {
        "kind": kind,
        "launch_identity": observed_launch,
        "admission_request_id": observed_request or recorded_request,
        "admission_identity": observed_identity or recorded_identity,
        "name": observed_name or reserved_name,
        "pid": observed_pid,
        "process_identity_token": observed_token,
        "artifacts_dir": observed_dir,
        "workspace_num": workspace_num,
        "workspace_dir": workspace_dir,
        "launch_identity_matches": launch_matches,
        "workspace_matches": workspace_matches,
        "lineage_matches": lineage_matches,
        "inheritance_acknowledged": inheritance_ack,
        "name_only": name_only,
    }


def successor_artifacts_dir(
    record: Mapping[str, Any],
    *,
    deps: ReconcileDeps | RecoveryDeps | None = None,
) -> str | None:
    direct = clean_string(record.get("successor_artifacts_dir"))
    if direct:
        return direct
    seams = _as_reconcile_seams(deps)
    if seams.load_successor_artifacts is not None:
        try:
            value = seams.load_successor_artifacts(record)
        except Exception:
            value = None
        if clean_string(value):
            return clean_string(value)
    reserved = clean_string(record.get("reserved_successor_name"))
    if not reserved:
        return None
    try:
        from sase.agent.names import find_named_agent
        from sase.agent.names._lookup_named import AgentNamedLookupUnavailable
    except Exception:
        return None
    try:
        found = find_named_agent(reserved)
    except AgentNamedLookupUnavailable as exc:
        raise RecoveryRefusal(
            "lookup_unavailable",
            f"Cannot verify reserved successor {reserved!r}: {exc}",
        ) from exc
    except Exception:
        return None
    return clean_string(getattr(found, "artifacts_dir", None))


#: Admission journal proof that the reserved request never dispatched.
#: Shared with the resume path so there is one definition of "not dispatched".
NOT_DISPATCHED_ADMISSION_STATES = frozenset({"missing", "cancelled", "rejected"})


def admission_proves_not_dispatched(admission: Mapping[str, Any] | None) -> bool:
    """Return whether the journal proves the request never dispatched.

    Positive proof only: ``missing``, ``cancelled``, or terminally
    failed/rejected ``launch_error``. An unreadable (``None``) or
    ``uncertain`` journal stays uncertain.
    """
    if not isinstance(admission, Mapping):
        return False
    state = clean_string(admission.get("state")) or ""
    if state in NOT_DISPATCHED_ADMISSION_STATES:
        return True
    if state == "launch_error":
        receipt_state = clean_string(admission.get("receipt_state")) or ""
        if receipt_state in {"failed", "rejected"}:
            return True
        receipt = admission.get("receipt")
        if isinstance(receipt, Mapping):
            receipt_state = clean_string(receipt.get("state")) or ""
            if receipt_state in {"failed", "rejected"}:
                return True
    return False


def _successor_kind(
    *,
    record: Mapping[str, Any],
    admission: Mapping[str, Any] | None,
    ack: Mapping[str, Any] | None,
    meta: Mapping[str, Any] | None,
    artifacts_dir: str | None,
    recorded_launch: str | None,
    recorded_request: str | None,
    seams: ReconcileDeps,
) -> str:
    if admission is not None:
        state = clean_string(admission.get("state")) or ""
        admission_request = clean_string(admission.get("request_id"))
        if state == "mismatch" or (
            recorded_request
            and admission_request
            and admission_request != recorded_request
        ):
            return "mismatched"
        # Proven-absent launches return to held through Rust: the journal
        # proves the reserved request is missing, cancelled, or terminally
        # failed/rejected, and no ack, child metadata, or successor
        # artifacts exist. Unreadable or uncertain journals stay uncertain.
        if admission_proves_not_dispatched(admission):
            if ack is None and meta is None and not _successor_completed(artifacts_dir):
                return "not_dispatched"
        if (
            state == "launched"
            and admission.get("in_flight") is False
            and ack is None
            and _ack_is_absent(artifacts_dir)
        ):
            process_state, successor_pid = _successor_process_state(
                record=record,
                meta=meta,
                artifacts_dir=artifacts_dir,
                seams=seams,
            )
            if process_state == "live":
                return "live"
            if process_state in {"gone", "unlocated"}:
                if _workspace_claims_allow_vacated(
                    record, successor_pid=successor_pid, seams=seams
                ):
                    return "vacated"
                return "uncertain"
            return "uncertain"
        if state in {"submitted", "reserved", "waiting", "checking", "eligible"}:
            return "queued"
        if state in {"missing", "mismatch"} and not recorded_launch:
            return "absent"
        if state == "uncertain":
            return "uncertain"
    if ack is None and meta is None and artifacts_dir is None:
        if recorded_launch or recorded_request:
            return "uncertain"
        return "absent"
    if _successor_completed(artifacts_dir):
        return "completed"
    return "live"


def _ack_is_absent(artifacts_dir: str | None) -> bool:
    if not artifacts_dir:
        return True
    from sase.agent.hijack._recovery_successor_common import RECOVERY_ACK_FILENAME

    try:
        (Path(artifacts_dir) / RECOVERY_ACK_FILENAME).stat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _successor_process_state(
    *,
    record: Mapping[str, Any],
    meta: Mapping[str, Any] | None,
    artifacts_dir: str | None,
    seams: ReconcileDeps,
) -> tuple[str, int | None]:
    """Classify whether recorded successor process identities are still live."""
    candidates = [
        (
            record_pid(record.get("successor_pid")),
            clean_string(record.get("successor_process_identity_token")),
        ),
        (
            record_pid((meta or {}).get("pid")),
            clean_string((meta or {}).get("process_identity")),
        ),
    ]
    candidates = [(pid, token) for pid, token in candidates if pid is not None]
    if not candidates:
        if clean_string(record.get("successor_process_identity_token")):
            return "uncertain", None
        return ("unlocated", None) if artifacts_dir is None else ("uncertain", None)

    saw_uncertain = False
    saw_gone = False
    first_pid: int | None = None
    for pid, token in candidates:
        assert pid is not None
        if first_pid is None:
            first_pid = pid
        if not _pid_live(pid, seams=seams):
            saw_gone = True
            continue
        if not token:
            saw_uncertain = True
            continue
        observed = _observe_process_identity(pid, seams=seams)
        if observed == token:
            return "live", pid
        if observed is None:
            saw_uncertain = True
            continue
        # The pid has been recycled or otherwise no longer identifies the
        # launched successor. Claim ownership is checked separately below.
    if saw_uncertain:
        return "uncertain", first_pid
    return ("gone", first_pid) if saw_gone or candidates else ("uncertain", None)


def _observe_process_identity(pid: int, *, seams: ReconcileDeps) -> str | None:
    if seams.process_identity_token is not None:
        try:
            return seams.process_identity_token(int(pid)) or None
        except Exception:
            return None
    return _process_identity_token(pid)


def _workspace_claims_allow_vacated(
    record: Mapping[str, Any],
    *,
    successor_pid: int | None,
    seams: ReconcileDeps,
) -> bool:
    """Require an empty, held-owner, or dead-successor workspace claim."""
    project_file = clean_string(record.get("project_file"))
    workspace_num = record_workspace_num(record)
    held_owner = record_pid(
        record.get("expected_claim_owner_pid")
        if record.get("expected_claim_owner_pid") is not None
        else record.get("pid")
    )
    if not project_file or workspace_num is None or held_owner is None:
        return False
    try:
        # get_claimed_workspaces intentionally degrades read errors to an empty
        # list. Verify the project file itself is readable so those errors do
        # not turn an unknown claim store into proof that the workspace is free.
        Path(project_file).read_text(encoding="utf-8")
        if seams.load_workspace_claims is not None:
            claims = list(seams.load_workspace_claims(project_file))
        else:
            from sase.running_field import get_claimed_workspaces

            claims = list(get_claimed_workspaces(project_file))
    except Exception:
        return False
    matching = []
    for claim in claims:
        try:
            if int(claim.workspace_num) == workspace_num:
                matching.append(claim)
        except (AttributeError, TypeError, ValueError):
            return False
    if not matching:
        return True
    if len(matching) != 1:
        return False
    try:
        owner = int(matching[0].pid)
    except (AttributeError, TypeError, ValueError):
        return False
    if owner == held_owner:
        return True
    return bool(
        successor_pid is not None
        and owner == successor_pid
        and not _pid_live(owner, seams=seams)
    )


def _successor_completed(artifacts_dir: str | None) -> bool:
    if not artifacts_dir:
        return False
    try:
        payload = json.loads(
            (Path(artifacts_dir) / "done.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False
    if not isinstance(payload, Mapping):
        return False
    outcome = payload.get("outcome")
    return isinstance(outcome, str) and outcome.strip() != ""


def _observe_admission(
    request_id: str | None, *, seams: ReconcileDeps
) -> Mapping[str, Any] | None:
    if not request_id:
        return None
    observe = seams.observe_admission
    if observe is None:
        try:
            from sase.agent.hijack.recovery_admission import (
                observe_recovery_admission,
            )
        except Exception:
            return None
        observe = observe_recovery_admission
    try:
        result = observe(request_id)
    except Exception:
        return None
    return dict(result) if isinstance(result, Mapping) else None


def _read_ack(artifacts_dir: str | None) -> dict[str, Any] | None:
    if not artifacts_dir:
        return None
    try:
        from sase.agent.hijack.recovery_successor import read_recovery_ack
    except Exception:
        return None
    try:
        ack = read_recovery_ack(artifacts_dir)
    except Exception:
        return None
    return dict(ack) if isinstance(ack, Mapping) else None


def _read_meta(artifacts_dir: str | None) -> dict[str, Any] | None:
    if not artifacts_dir:
        return None
    try:
        from sase.history.chat_fork.common import load_json_object
    except Exception:
        try:
            from history.chat_fork.common import load_json_object  # type: ignore
        except Exception:
            return None
    try:
        value = load_json_object(Path(artifacts_dir) / "agent_meta.json")
    except Exception:
        return None
    return dict(value) if isinstance(value, Mapping) else None


def _meta_workspace_num(
    meta: Mapping[str, Any] | None, ack: Mapping[str, Any] | None
) -> int | None:
    for source in (ack, meta):
        if not isinstance(source, Mapping):
            continue
        for key in ("workspace_num", "workspaceNum"):
            try:
                value = int(source.get(key))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return None


def _lineage_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            payload = json.loads(value)
        except ValueError:
            return {}
        return dict(payload) if isinstance(payload, Mapping) else {}
    return {}


def _expected_lineage(record: Mapping[str, Any]) -> dict[str, Any]:
    lineage: dict[str, Any] = {
        "hijack_id": clean_string(record.get("hijack_id")) or "",
        "predecessor": clean_string(record.get("agent_name")) or "",
    }
    return {key: value for key, value in lineage.items() if value}


def _pid_live(pid: int, *, seams: ReconcileDeps) -> bool:
    if seams.is_process_running is not None:
        try:
            return bool(seams.is_process_running(int(pid)))
        except Exception:
            return False
    try:
        from sase.ace.hooks.processes import is_process_running
    except Exception:
        return False
    try:
        return bool(is_process_running(int(pid)))
    except Exception:
        return False


def _process_identity_token(pid: int) -> str | None:
    try:
        from sase.core.process_identity import process_identity_token
    except Exception:
        return None
    try:
        token = process_identity_token(int(pid))
    except Exception:
        return None
    return token or None


def _same_path(left: str | None, right: str | None) -> bool:
    import os

    if not left or not right:
        return False
    try:
        return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
            os.path.normpath(right)
        )
    except Exception:
        return False
