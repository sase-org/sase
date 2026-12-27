"""Request and resource models for notification gates."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.notification_gates.model_operations import GateOperation
from sase.notification_gates.model_options import (
    GateGroup,
    GateOption,
    normalize_gate_structure,
    normalize_primary_branch,
)
from sase.notification_gates.model_turn import (
    GateTurnSpec,
    subset_branches_allowed,
)
from sase.notification_gates.model_validation import (
    GATE_REQUEST_SCHEMA_VERSION,
    GateError,
    json_object,
    reject_unknown_fields,
    validate_identifier,
    validate_relative_path,
)


@dataclass(frozen=True)
class GateResource:
    """A file copied or generated inside a gate bundle."""

    path: str
    role: str
    executable: bool = False
    content: str | None = None
    source: Path | None = None

    @classmethod
    def from_mapping(cls, value: object, index: int) -> GateResource:
        field = f"resources[{index}]"
        data = json_object(value, field)
        reject_unknown_fields(
            data,
            {"path", "role", "executable", "content", "source"},
            field,
        )
        path = validate_relative_path(data.get("path"), f"{field}.path")
        role = data.get("role", "attachment")
        if role not in {"attachment", "command", "editable", "preview"}:
            raise GateError(
                "invalid_resource",
                f"{field}.role",
                "resource role must be attachment, command, editable, or preview",
            )
        content = data.get("content")
        source_value = data.get("source")
        if (content is None) == (source_value is None):
            raise GateError(
                "invalid_resource",
                field,
                "resource must provide exactly one of content or source",
            )
        if content is not None and not isinstance(content, str):
            raise GateError(
                "invalid_resource", f"{field}.content", "content must be a string"
            )
        if source_value is not None and (
            not isinstance(source_value, str) or not source_value
        ):
            raise GateError(
                "invalid_resource", f"{field}.source", "source must be a path"
            )
        executable = data.get("executable", role == "command")
        if not isinstance(executable, bool):
            raise GateError(
                "invalid_resource",
                f"{field}.executable",
                "executable must be a boolean",
            )
        if executable and role != "command":
            raise GateError(
                "invalid_resource",
                f"{field}.executable",
                "only command resources may be executable",
            )
        return cls(
            path=path,
            role=role,
            executable=executable,
            content=content,
            source=Path(source_value).expanduser()
            if source_value is not None
            else None,
        )

    def envelope_dict(self) -> dict[str, Any]:
        """Project the durable resource record stored in the envelope.

        A resource copied from ``source:`` records that path as its
        ``origin``. It is the generic mechanism by which an ``edit_file``
        action declaring ``edit_target: "origin"`` knows which durable file to
        open, instead of the bundle copy the reviewer's edit would be
        overwritten from after approval.
        """
        record: dict[str, Any] = {
            "path": self.path,
            "role": self.role,
            "executable": self.executable,
        }
        if self.source is not None:
            record["origin"] = str(self.source)
        return record

    def to_dict(self) -> dict[str, Any]:
        """Project the full-fidelity authoring form of this resource.

        Unlike :meth:`envelope_dict`, this preserves ``content`` or
        ``source`` so ``GateSpec.from_mapping`` re-parses the same resource.
        The publisher resolves ``source`` against staged snapshot bytes, but
        the original path stays intact so ``edit_target: "origin"`` still
        opens the user's file.
        """
        record: dict[str, Any] = {
            "path": self.path,
            "role": self.role,
            "executable": self.executable,
        }
        if self.content is not None:
            record["content"] = self.content
        if self.source is not None:
            record["source"] = str(self.source)
        return record


@dataclass(frozen=True)
class _GateAuto:
    """Common automatic-resolution request interpreted by the kind adapter.

    ``policy`` is the creator's autonomy record snapshot, attached by the
    plan and question spec builders from the live record. The gate service
    evaluates exactly once from this snapshot; a hand-built spec that
    carries ``enabled`` and ``argument`` but no ``policy`` is translated
    through core from the argument instead.
    """

    enabled: bool = False
    argument: str | None = None
    policy: dict[str, Any] | None = None

    @classmethod
    def from_value(cls, value: object) -> _GateAuto:
        if value is None:
            return cls()
        if isinstance(value, bool):
            return cls(enabled=value)
        data = json_object(value, "auto")
        reject_unknown_fields(data, {"enabled", "argument", "policy"}, "auto")
        enabled = data.get("enabled", False)
        argument = data.get("argument")
        policy = data.get("policy")
        if not isinstance(enabled, bool):
            raise GateError(
                "invalid_auto", "auto.enabled", "auto.enabled must be a boolean"
            )
        if argument is not None and not isinstance(argument, str):
            raise GateError(
                "invalid_auto", "auto.argument", "auto.argument must be a string"
            )
        if policy is not None and not isinstance(policy, dict):
            raise GateError(
                "invalid_auto", "auto.policy", "auto.policy must be an object"
            )
        return cls(
            enabled=enabled,
            argument=argument,
            policy=dict(policy) if policy is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "enabled": self.enabled,
            "argument": self.argument,
        }
        if self.policy is not None:
            record["policy"] = dict(self.policy)
        return record


@dataclass(frozen=True)
class GateSpec:
    """Validated input to the gate creation service."""

    schema_version: int
    kind: str
    request_id: str | None
    producer: dict[str, Any]
    continuation_mode: str
    gate_timeout_seconds: float | None
    payload: dict[str, Any]
    presentation: dict[str, Any]
    query: str
    options: tuple[GateOption, ...]
    groups: tuple[GateGroup, ...]
    branches: tuple[tuple[str, ...], ...]
    primary_branch: tuple[str, ...]
    operations: tuple[GateOperation, ...]
    resources: tuple[GateResource, ...]
    auto: _GateAuto
    turn: GateTurnSpec | None = None
    # Internal marker: the caller accepts responsibility for the gate-turn
    # row. Set only by the gate-turn transaction (after it registers the
    # member row) or by tests that establish their own rows. Never parsed
    # from request mappings, so raw JSON cannot claim it.
    turn_row_managed: bool = False

    @property
    def shell(self) -> GateTurnSpec | None:
        """Deprecated alias for :attr:`turn` (legacy sase-shell spelling)."""

        return self.turn

    @classmethod
    def from_mapping(cls, value: object) -> GateSpec:
        data = json_object(value, "request")
        schema_version = data.get("schema_version")
        if (
            type(schema_version) is not int
            or schema_version != GATE_REQUEST_SCHEMA_VERSION
        ):
            raise GateError(
                "unsupported_schema",
                "schema_version",
                "schema_version must be 3; expected a v3 gate request with "
                "query, options, primary_branch, and optional groups "
                "(choices/extras are unsupported)",
            )
        reject_unknown_fields(
            data,
            {
                "schema_version",
                "kind",
                "request_id",
                "producer",
                "continuation_mode",
                "gate_timeout_seconds",
                "payload",
                "presentation",
                "notification",
                "query",
                "options",
                "groups",
                "primary_branch",
                "operations",
                "resources",
                "assets",
                "auto",
                "shell",
                "turn",
            },
            "request",
        )
        kind = validate_identifier(data.get("kind"), "kind")
        raw_request_id = data.get("request_id")
        request_id = (
            None
            if raw_request_id is None
            else validate_identifier(raw_request_id, "request_id")
        )
        raw_continuation = data.get("continuation_mode")
        if raw_continuation is None:
            continuation: str | None = None
        else:
            if not isinstance(raw_continuation, str) or not raw_continuation.strip():
                raise GateError(
                    "invalid_request",
                    "continuation_mode",
                    "continuation_mode must be a non-empty string",
                )
            continuation = raw_continuation.strip()
            # Authored requests accept the retired ``gate_shell`` spelling
            # as ``gate_turn``.
            from sase.agent.legacy_sase_shell_syntax import (
                normalize_continuation_mode,
            )

            normalized_continuation = normalize_continuation_mode(continuation)
            assert isinstance(normalized_continuation, str)
            continuation = normalized_continuation
        timeout = data.get("gate_timeout_seconds")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise GateError(
                    "invalid_timeout",
                    "gate_timeout_seconds",
                    "gate_timeout_seconds must be a positive number",
                )
            timeout = float(timeout)
            if timeout <= 0:
                raise GateError(
                    "invalid_timeout",
                    "gate_timeout_seconds",
                    "gate_timeout_seconds must be a positive number",
                )
        from sase.notification_gates.gate_copy import normalize_gate_copy
        from sase.notification_gates.registry import adapter_for_kind

        adapter = adapter_for_kind(kind)
        query, options, groups, branches = normalize_gate_structure(
            data.get("query"),
            data.get("options"),
            data.get("groups", []),
            default_feedback=adapter.default_feedback,
        )
        primary_branch = normalize_primary_branch(data.get("primary_branch"), branches)
        from sase.agent.legacy_sase_shell_syntax import normalize_gate_spec_block

        # Authored specs accept a retired ``shell`` block as ``turn``; both
        # blocks together raise naming ``turn``.
        try:
            normalized_spec = normalize_gate_spec_block(data)
        except ValueError as exc:
            raise GateError("invalid_request", "turn", str(exc)) from exc
        turn_data = normalized_spec.get("turn")
        shell = (
            GateTurnSpec.from_mapping(
                turn_data,
                branches=branches,
                allow_branch_subsets=subset_branches_allowed(kind),
            )
            if turn_data is not None
            else None
        )
        if shell is not None:
            if continuation is None:
                # A turn block without an explicit mode keeps the turn: every
                # other turn-backed kind records an explicit mode (sudo
                # records "gate_turn"), so derive the same default instead of
                # the turn-less "none" that drops the block at creation time.
                continuation = "gate_turn"
            elif continuation == "none":
                raise GateError(
                    "invalid_request",
                    "continuation_mode",
                    "continuation_mode must not be 'none' when the request "
                    "declares a turn block: 'none' discards the turn, so no "
                    "gate-turn row is registered. Omit continuation_mode to "
                    "use the derived 'gate_turn' mode, or drop the turn block.",
                )
        elif continuation is None:
            continuation = "none"
        raw_operations = data.get("operations", [])
        if not isinstance(raw_operations, list):
            raise GateError(
                "invalid_request", "operations", "operations must be an array"
            )
        operations = tuple(
            GateOperation.from_mapping(operation, index)
            for index, operation in enumerate(raw_operations)
        )
        raw_resources = data.get("resources", data.get("assets", []))
        if not isinstance(raw_resources, list):
            raise GateError(
                "invalid_request", "resources", "resources must be an array"
            )
        resources = tuple(
            GateResource.from_mapping(resource, index)
            for index, resource in enumerate(raw_resources)
        )
        if "resources" in data and "assets" in data:
            raise GateError(
                "invalid_request",
                "resources",
                "use resources or assets, not both",
            )
        if "presentation" in data and "notification" in data:
            raise GateError(
                "invalid_request",
                "presentation",
                "use presentation or notification, not both",
            )
        assert continuation is not None
        return cls(
            schema_version=GATE_REQUEST_SCHEMA_VERSION,
            kind=kind,
            request_id=request_id,
            producer=json_object(data.get("producer", {}), "producer"),
            continuation_mode=continuation,
            gate_timeout_seconds=timeout,
            payload=json_object(data.get("payload", {}), "payload"),
            presentation=normalize_gate_copy(
                kind,
                json_object(
                    data.get("presentation", data.get("notification", {})),
                    "presentation",
                ),
            ),
            query=query,
            options=options,
            groups=groups,
            branches=branches,
            primary_branch=primary_branch,
            operations=operations,
            resources=resources,
            auto=_GateAuto.from_value(data.get("auto")),
            turn=shell,
        )

    def to_dict(self) -> dict[str, Any]:
        """Project the canonical authoring form of this spec.

        ``GateSpec.from_mapping`` re-parses the result into an equal spec, so
        a staged payload can persist the normalized spec and the publisher
        can rehydrate it after the CLI environment is gone. ``branches`` is
        derived from ``query`` and is not persisted. ``turn_row_managed``
        stays host-internal and is never emitted: user JSON must not acquire
        permission to assert that a gate-turn row already exists.
        """
        return {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "request_id": self.request_id,
            "producer": dict(self.producer),
            "continuation_mode": self.continuation_mode,
            "gate_timeout_seconds": self.gate_timeout_seconds,
            "payload": dict(self.payload),
            "presentation": dict(self.presentation),
            "query": self.query,
            "options": [option.to_dict() for option in self.options],
            "groups": [group.to_dict() for group in self.groups],
            "primary_branch": list(self.primary_branch),
            "operations": [operation.to_dict() for operation in self.operations],
            "resources": [resource.to_dict() for resource in self.resources],
            "auto": self.auto.to_dict(),
            "turn": None if self.turn is None else self.turn.to_dict(),
        }
