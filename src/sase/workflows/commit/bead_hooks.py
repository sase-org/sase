"""Commit-time bead tagging, synchronization, and explicit close handling."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sase.bead.project import BEADS_DIRNAME
from sase.core.bead_action_facade import (
    bead_action_wire_schema_version,
    decide_bead_action,
    parse_bead_action_field,
)
from sase.env_contracts import WORKSPACE_PIN_ENV_VARS
from sase.output import print_status
from sase.workflows.commit.hook_utils import get_repo_root

if TYPE_CHECKING:
    from sase.sdd.store import SddStore

_SDD_REPO_ENV_VARS = (
    "SASE_SDD_DIR",
    "SASE_SDD_PLANS_DIR",
    "SASE_SDD_BEADS_DIR",
    "SASE_SDD_RESEARCH_DIR",
)


@dataclass(frozen=True)
class _RepositoryPolicyFacts:
    """Repository facts passed into the core bead-action policy."""

    scope: str
    primary_identified: bool


@dataclass(frozen=True)
class BeadCloseFacts:
    """Authoritative bead facts needed before accepting a done close."""

    bead_status: str
    return_required: bool
    return_present: bool
    answer_required: bool = False
    answer_present: bool = False

    def policy_fields(self) -> dict[str, object]:
        """Return these facts as core bead-action policy fields.

        The answer facts are sent only for a bead that requires an answer:
        a core that predates them refuses unknown fields.
        """

        fields: dict[str, object] = {
            "bead_status": self.bead_status,
            "return_required": self.return_required,
            "return_present": self.return_present,
        }
        if self.answer_required:
            fields["answer_required"] = True
            fields["answer_present"] = self.answer_present
        return fields


class BeadActionPolicyError(RuntimeError):
    """Raised when explicit bead-action policy refuses the workflow."""


def apply_bead_commit_tag(
    payload: dict,
    *,
    store: SddStore | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> None:
    """Append or update the payload's linked ``SASE_BEAD`` footer tag."""

    bead_id = payload.get("bead_id")
    if not bead_id:
        return

    from sase.bead_pages.links import resolve_bead_commit_tag
    from sase.workflows.commit.runtime_tags import (
        parse_trailing_commit_tag_values,
        update_trailing_commit_tags,
    )

    message = str(payload.get("message", "") or "")
    bead_value = resolve_bead_commit_tag(str(bead_id), store=store, cwd=cwd)
    existing = parse_trailing_commit_tag_values(message)
    updates = {
        "BEAD": bead_value,
        **{key: value for key, value in existing.items() if key != "BEAD"},
    }
    payload["message"] = update_trailing_commit_tags(
        message,
        updates,
        remove_keys=set(existing) | {"BEAD"},
    )


def handle_beads(payload: dict, cwd: str, *, method: str = "create_commit") -> None:
    """Sync beads best-effort after the workflow-level bead-action preflight."""
    del method
    bead_id = payload.get("bead_id")
    has_bead_dir = (
        os.path.isdir(os.path.join(cwd, BEADS_DIRNAME))
        or os.path.isdir(os.path.join(cwd, ".beads"))
        or os.path.isdir(os.path.join(cwd, "sase", "repos", "beads"))
    )

    if bead_id or has_bead_dir:
        _run_bead_command(["sase", "bead", "sync"], cwd)


def validate_bead_action_before_commit(
    payload: dict,
    cwd: str,
    *,
    method: str = "create_commit",
) -> bool:
    """Return whether bead-action policy allows this workflow to start."""

    try:
        decision = _bead_action_decision(payload, cwd, method=method)
    except (TypeError, ValueError, BeadActionPolicyError) as exc:
        print_status(str(exc), "error")
        return False

    disposition = str(decision.get("disposition") or "")
    bead_id = decision.get("bead_id")
    if disposition == "keep" and isinstance(bead_id, str) and bead_id:
        print_status(
            f"Bead {bead_id} will be left unchanged by explicit -B keep.",
            "info",
        )
    elif disposition == "close" and isinstance(bead_id, str) and bead_id:
        print_status(
            f"Bead {bead_id} will be closed after the commit because -B close "
            "was requested.",
            "info",
        )
    elif disposition == "close_idempotent" and isinstance(bead_id, str) and bead_id:
        print_status(
            f"Bead {bead_id} is already closed; explicit -B close is idempotent.",
            "info",
        )
    return True


def close_assigned_bead_after_commit(
    payload: dict,
    cwd: str,
    *,
    method: str,
    strict: bool = False,
) -> bool:
    """Close the assigned bead only for an explicit allowed ``-B close``."""

    try:
        decision = _bead_action_decision(payload, cwd, method=method)
    except (TypeError, ValueError, BeadActionPolicyError) as exc:
        message = f"Bead close refused: {exc}"
        if strict:
            raise BeadActionPolicyError(message) from exc
        print_status(message, "warning")
        return False

    bead_id = decision.get("bead_id")
    if decision.get("disposition") == "close_idempotent" and isinstance(bead_id, str):
        print_status(
            f"Explicit bead close for {bead_id} is already satisfied.",
            "info",
        )
        return True
    if not decision.get("close_bead") or not isinstance(bead_id, str) or not bead_id:
        return False

    note = _explicit_close_note(bead_id, payload, cwd, method=method)
    result = _run_bead_command(
        [
            "sase",
            "bead",
            "close",
            bead_id,
            "--resolution",
            "done",
            "--note",
            note,
        ],
        cwd,
    )
    if result is not None and result.returncode == 0:
        from sase.bead.runs import delivered_bead_ids_from_output

        delivered = delivered_bead_ids_from_output(
            _decoded_command_output(result.stdout)
        )
        delivering = f", delivering {', '.join(delivered)}," if delivered else ""
        print_status(
            f"Closed assigned bead {bead_id}{delivering} after explicit -B close.",
            "success",
        )
        return True

    message = _close_failed_message(bead_id, result)
    print_status(message, "warning")
    if strict:
        raise BeadActionPolicyError(message)
    return False


def _bead_action_decision(
    payload: dict,
    cwd: str,
    *,
    method: str,
) -> dict[str, object]:
    """Collect Python facts and delegate bead-action policy to Rust."""

    raw_bead_id = payload.get("bead_id")
    bead_id = str(raw_bead_id).strip() if raw_bead_id else ""
    facts = _repository_policy_facts(cwd)
    request: dict[str, object] = {
        "schema_version": bead_action_wire_schema_version(),
        "commit_method": method,
        "repository_scope": facts.scope,
        "primary_repository_identified": facts.primary_identified,
        "legacy_do_not_close_bead": "do_not_close_bead" in payload,
    }
    if bead_id:
        request["assigned_bead_id"] = bead_id
    bead_action = parse_bead_action_field(payload)
    if "bead_action" in payload:
        request["bead_action"] = bead_action
    if bead_action == "close":
        if bead_id:
            from sase.bead.swarm_owner import swarm_owner_refusal

            refusal = swarm_owner_refusal(bead_id)
            if refusal is not None:
                raise BeadActionPolicyError(refusal)
        request.update(bead_close_facts(bead_id, cwd).policy_fields())
    return decide_bead_action(request)


def bead_status_fact(bead_id: str, cwd: str) -> str:
    """Return just the assigned bead status for status-only callers."""

    if not bead_id:
        return "unchecked"
    issue = _resolve_bead_issue(bead_id, cwd)
    if issue is None:
        return "unreadable"
    return _status_fact(issue, strict=False)


def bead_close_facts(bead_id: str, cwd: str) -> BeadCloseFacts:
    """Read status and return policy together from one authoritative issue read."""

    if not bead_id:
        return BeadCloseFacts("unchecked", False, False)
    detail = _resolve_bead_detail(bead_id, cwd)
    if detail is None:
        return _unreadable_close_facts()
    from sase.bead.return_codec import BEAD_RETURN_FACTS_SCHEMA_VERSION

    schema_version = detail.get("bead_return_facts_schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != BEAD_RETURN_FACTS_SCHEMA_VERSION
    ):
        return _unreadable_close_facts()
    issue = detail.get("issue")
    if not isinstance(issue, dict):
        return _unreadable_close_facts()
    return_required = issue.get("close_requires_return", False)
    answer_required = issue.get("close_requires_answer", False)
    if not isinstance(return_required, bool) or not isinstance(answer_required, bool):
        return _unreadable_close_facts()
    raw_return = issue.get("return")
    if raw_return is not None and not _valid_return_fact(raw_return):
        return _unreadable_close_facts()
    return BeadCloseFacts(
        _status_fact(issue),
        return_required,
        raw_return is not None,
        answer_required=answer_required,
        answer_present=_answers_or_reports_no_answer(raw_return),
    )


def _answers_or_reports_no_answer(value: object) -> bool:
    """Return whether a stored return satisfies an answer requirement.

    A ``partial`` or ``declined`` return needs no receipt: it says that no
    answer was found. Core applies the same rule when the bead closes.
    """

    return isinstance(value, dict) and (
        value.get("answer_digest") is not None or value.get("outcome") != "done"
    )


def _status_fact(issue: dict[str, object], *, strict: bool = True) -> str:
    status = _issue_text(issue, "status")
    if status == "in_progress":
        return "in_progress"
    if status == "closed":
        return "closed"
    if status in {"open", "ready", "claimed", "snoozed"}:
        return "other"
    if status and not strict:
        return "other"
    return "unreadable"


def _valid_return_fact(value: object) -> bool:
    """Check that a stored return is a well-formed typed record."""

    if not isinstance(value, dict):
        return False
    if not all(
        isinstance(value.get(key), str)
        for key in ("outcome", "summary", "verify", "recorded_by", "recorded_at")
    ):
        return False
    evidence = value.get("evidence", [])
    if not isinstance(evidence, list) or not all(
        isinstance(item, str) for item in evidence
    ):
        return False
    if evidence and (
        not 1 <= len(evidence) <= 12
        or any(
            not item or len(item) > 200 or any(char.isspace() for char in item)
            for item in evidence
        )
    ):
        return False
    no_evidence = value.get("no_evidence")
    if no_evidence is not None and not isinstance(no_evidence, str):
        return False
    if no_evidence is not None and (not no_evidence.strip() or len(no_evidence) > 160):
        return False
    if len(value["summary"]) > 160 or len(value["verify"]) > 240:
        return False
    run = value.get("run")
    if run is not None and not isinstance(run, str):
        return False
    schema_version = value.get("schema_version", 1)
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        return False
    from sase.bead.return_codec import return_from_dict

    record = return_from_dict(value)
    if record is None:
        return False
    try:
        record.validate()
    except (TypeError, ValueError):
        return False
    return True


def _unreadable_close_facts() -> BeadCloseFacts:
    return BeadCloseFacts("unreadable", False, False)


def _run_bead_command(
    args: list[str],
    cwd: str,
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes] | None:
    """Run a bead command best-effort, tolerating missing sase binary."""

    try:
        return subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            check=False,
            env=env,
        )
    except FileNotFoundError:
        print_status("Skipping bead command: `sase` CLI not found.", "warning")
        return None


def _resolve_bead_detail(bead_id: str, cwd: str) -> dict[str, object] | None:
    """Return bead show JSON or ``None`` when the issue cannot be read."""

    from sase.bead.bead_views import SASE_BEAD_SKIP_VIEW_LOG

    env = {**os.environ, SASE_BEAD_SKIP_VIEW_LOG: "1"}
    result = _run_bead_command(
        ["sase", "bead", "show", bead_id, "--format", "json"],
        cwd,
        env=env,
    )
    if result is None or result.returncode != 0:
        return None
    try:
        detail = json.loads(_decoded_command_output(result.stdout))
    except ValueError:
        return None
    if not isinstance(detail, dict):
        return None
    return {str(key): value for key, value in detail.items()}


def _resolve_bead_issue(bead_id: str, cwd: str) -> dict[str, object] | None:
    """Return *bead_id*'s issue dict, or ``None`` when it cannot be determined."""

    detail = _resolve_bead_detail(bead_id, cwd)
    issue = detail.get("issue") if detail is not None else None
    if not isinstance(issue, dict):
        return None
    return {str(key): value for key, value in issue.items()}


def _issue_text(issue: dict[str, object], key: str) -> str | None:
    value = issue.get(key)
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _repository_policy_facts(cwd: str) -> _RepositoryPolicyFacts:
    try:
        repo_root = get_repo_root(cwd)
        if not repo_root:
            return _RepositoryPolicyFacts("unknown", False)
        repo_real = os.path.realpath(repo_root)
        for path, scope in _non_primary_scope_paths():
            if os.path.realpath(path) == repo_real:
                return _RepositoryPolicyFacts(scope, False)
        for path in _primary_workspace_paths():
            if os.path.realpath(path) == repo_real:
                return _RepositoryPolicyFacts("primary", True)
    except Exception:
        return _RepositoryPolicyFacts("unknown", False)
    return _RepositoryPolicyFacts("unknown", False)


def _primary_workspace_paths() -> list[str]:
    return [
        value.strip()
        for key in WORKSPACE_PIN_ENV_VARS
        if (value := os.environ.get(key, "")).strip()
    ]


def _non_primary_scope_paths() -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []
    from sase._linked_repo_env import (
        LINKED_REPO_ENV_PREFIX,
        LINKED_REPO_ENV_SUFFIXES,
        SIBLING_REPO_ENV_PREFIX,
        SIBLING_REPO_ENV_SUFFIXES,
        linked_repo_metadata_from_env,
    )

    for item in linked_repo_metadata_from_env():
        scope = "sdd" if item.get("kind") == "sidecar" else "linked"
        for key in ("workspace_dir", "primary_dir"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                paths.append((value.strip(), scope))
    for key, value in os.environ.items():
        if (
            (
                key.startswith(LINKED_REPO_ENV_PREFIX)
                and key.endswith(LINKED_REPO_ENV_SUFFIXES)
            )
            or (
                key.startswith(SIBLING_REPO_ENV_PREFIX)
                and key.endswith(SIBLING_REPO_ENV_SUFFIXES)
            )
        ) and value.strip():
            paths.append((value.strip(), "linked"))

    for key in _SDD_REPO_ENV_VARS:
        value = os.environ.get(key, "").strip()
        if value:
            paths.append((value, "sdd"))
    return paths


def _explicit_close_note(
    bead_id: str,
    payload: dict,
    cwd: str,
    *,
    method: str,
) -> str:
    subject = _commit_subject(payload)
    sha = _resolve_short_head(cwd)
    landed = f"{method} landed"
    if sha:
        landed = f"{landed} {sha}"
    if subject:
        landed = f'{landed} ("{subject}")'
    return (
        f"Closed by explicit `sase stitch create -B close` after {landed}. "
        "The commit author requested bead completion after verifying the bead scope. "
        f"Reopen with `sase bead open {bead_id}` if more work remains."
    )


def _close_failed_message(
    bead_id: str,
    result: subprocess.CompletedProcess[bytes] | None,
) -> str:
    detail = (
        "the `sase` CLI was not found"
        if result is None
        else (f"`sase bead close` exited {result.returncode}")
    )
    output = ""
    if result is not None:
        output = _decoded_command_output(result.stderr) or _decoded_command_output(
            result.stdout
        )
        if output:
            output = f": {_truncate_for_status(output)}"
    return (
        f"Explicit close failed for bead {bead_id}: {detail}{output}. The commit "
        "may already exist; fix the bead close failure, then run "
        "`sase stitch create --resume`."
    )


def _commit_subject(payload: dict) -> str:
    message = str(payload.get("message") or "")
    for line in message.splitlines():
        subject = line.strip()
        if subject:
            return subject
    return ""


def _resolve_short_head(cwd: str) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            cwd=cwd,
            check=False,
        )
    except Exception:
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _truncate_for_status(text: str, *, limit: int = 240) -> str:
    flattened = " ".join(text.split())
    if len(flattened) <= limit:
        return flattened
    return f"{flattened[: limit - 3]}..."


def _decoded_command_output(output: bytes | str | object) -> str:
    if isinstance(output, bytes):
        return output.decode(errors="replace").strip()
    if isinstance(output, str):
        return output.strip()
    return ""
