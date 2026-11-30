"""Durable viewer-local ledger for remote attention toast deduplication."""

from __future__ import annotations

import copy
import fcntl
import json
import os
import time
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.core.state_write_guard import assert_test_state_write_isolated
from sase.memory.locks import locked_file

ATTENTION_NOTICES_SCHEMA_VERSION = 2
ATTENTION_NOTICES_FILENAME = "attention_notices.json"
ATTENTION_NOTICES_LOCK_TIMEOUT_SECONDS = 2.0
ATTENTION_NOTICES_RETENTION_SECONDS = 7 * 24 * 60 * 60.0

_V1_STORE_FIELDS = frozenset({"schema_version", "entries"})
_V2_STORE_FIELDS = frozenset({"schema_version", "entries", "semantic_baselines"})


class _AttentionNoticesStoreError(RuntimeError):
    """Raised when the local attention-notices ledger cannot be read or written."""

    def __init__(self, message: str, *, path: Path | str | None = None) -> None:
        self.path = None if path is None else str(path)
        super().__init__(message if self.path is None else f"{message} ({self.path})")


def decide_and_persist_attention_notices(
    current_entries: Sequence[Mapping[str, Any]],
    *,
    semantic_digests: Sequence[str | None] | None = None,
    prior_entries: Mapping[str, Mapping[str, Any]] | None = None,
    retention_window_seconds: float = ATTENTION_NOTICES_RETENTION_SECONDS,
    now_unix: float | None = None,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Decide which pending entries deserve a fresh toast and persist the ledger.

    Announcing is keyed by full origin/request identity plus revision, so a
    reconnect that re-delivers the same request announces nothing while a new
    revision (a superseded and re-asked request) announces exactly once. With
    no current entries and no existing ledger, this performs no write: an idle
    host with nothing followed touches no new state.

    Entries with a known bead semantic digest additionally dedupe on meaning:
    a revision change that carries the same digest as the previously announced
    one (quiet corroboration such as a +1 refresh) announces nothing, while a
    changed digest announces once. A ledger written before semantic baselines
    existed adopts its baseline quietly on an unchanged revision; when the
    revision changed across that upgrade, the durable inbox row's prior entry
    (when available) decides corroboration-only versus reviewable change
    through the same activity decision the inbox uses. Merely gaining context
    is never itself a new event, and the legacy revision ledger is never
    dropped and replayed.
    """
    store_path = path or _attention_notices_store_path()
    if not current_entries and not store_path.is_file():
        return []
    now = time.time() if now_unix is None else now_unix
    digests = _aligned_digests(current_entries, semantic_digests)
    with _store_lock(store_path):
        payload = _read_payload(store_path)
        old_keys: set[str] = {
            key
            for record in payload["entries"]
            if (key := _dedup_key_of_record(record)) is not None
        }
        decision = require_rust_binding("fleet_decide_attention_notices")(
            [dict(entry) for entry in current_entries],
            payload["entries"],
            retention_window_seconds,
            now,
        )
        if not isinstance(decision, Mapping):
            raise _AttentionNoticesStoreError(
                "fleet_decide_attention_notices returned a non-object result",
                path=store_path,
            )
        ledger = decision.get("ledger")
        if not isinstance(ledger, list):
            raise _AttentionNoticesStoreError(
                "fleet_decide_attention_notices ledger must be a list",
                path=store_path,
            )
        announced = _announced_entries(decision.get("to_announce"))
        raw_version = payload["raw_version"]
        baselines = _prune_baselines(payload["baselines"], ledger)
        kept = _apply_semantic_dedup(
            announced,
            current_entries=current_entries,
            digests=digests,
            baselines=baselines,
            old_keys=old_keys,
            prior_entries=prior_entries,
        )
        baselines = _adopt_baselines(baselines, current_entries, digests, ledger)
        after = {
            "schema_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "entries": copy.deepcopy(ledger),
            "semantic_baselines": copy.deepcopy(baselines),
        }
        before_entries = payload["entries"]
        before_baselines = payload["baselines"]
        if (
            raw_version != ATTENTION_NOTICES_SCHEMA_VERSION
            or after["entries"] != before_entries
            or after["semantic_baselines"] != before_baselines
        ):
            _write_payload_atomic(store_path, after)
    return kept


def _aligned_digests(
    current_entries: Sequence[Mapping[str, Any]],
    semantic_digests: Sequence[str | None] | None,
) -> dict[str, str]:
    """Index validated incoming semantic digests by request dedup key."""
    if not semantic_digests:
        return {}
    digests: dict[str, str] = {}
    for entry, digest in zip(current_entries, semantic_digests, strict=False):
        if not isinstance(digest, str) or not digest:
            continue
        key = _dedup_key_of_entry(entry)
        if key is not None:
            digests[key] = digest
    return digests


def _announced_entries(to_announce: object) -> list[dict[str, Any]]:
    if not isinstance(to_announce, list):
        return []
    return [dict(entry) for entry in to_announce]


def _apply_semantic_dedup(
    announced: list[dict[str, Any]],
    *,
    current_entries: Sequence[Mapping[str, Any]],
    digests: Mapping[str, str],
    baselines: Mapping[str, Mapping[str, Any]],
    old_keys: set[str],
    prior_entries: Mapping[str, Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Filter revision-new announcements down to semantically new events.

    The legacy revision decision already suppressed same-revision repeats, so
    every entry here is either genuinely new or carries a changed revision.
    Entries without a known incoming digest keep the legacy verdict. Entries
    whose digest matches the previously announced baseline are quiet
    corroboration. Upgraded ledgers without a baseline consult the durable
    inbox row's prior entry when one is available.
    """
    if not announced or not digests:
        return announced
    incoming_json = {
        key: _canonical_entry_json(entry)
        for entry in current_entries
        if (key := _dedup_key_of_entry(entry)) is not None
    }
    kept: list[dict[str, Any]] = []
    for entry in announced:
        key = _dedup_key_of_entry(entry)
        digest = digests.get(key) if key is not None else None
        if key is None or digest is None:
            kept.append(entry)
            continue
        baseline = baselines.get(key)
        if baseline is not None:
            if baseline.get("digest") == digest:
                continue
            kept.append(entry)
            continue
        if key not in old_keys:
            kept.append(entry)
            continue
        if _is_quiet_upgrade(key, digest, incoming_json.get(key), prior_entries):
            continue
        kept.append(entry)
    return kept


def _is_quiet_upgrade(
    key: str,
    digest: str,
    incoming_json: str | None,
    prior_entries: Mapping[str, Mapping[str, Any]] | None,
) -> bool:
    """Decide whether an upgraded ledger row's revision change is quiet.

    Without a recorded baseline the durable inbox row's prior entry stands in
    for one: the same inbox activity decision compares the stored presentation
    with the incoming entry, so a corroboration-only refresh stays quiet while
    a reviewable change (or an unavailable comparison) announces.
    """
    prior = (prior_entries or {}).get(key)
    if not isinstance(prior, Mapping):
        return False
    on_disk_digest = prior.get("semantic_digest")
    on_disk_json = prior.get("entry_json")
    if not isinstance(on_disk_digest, str) and not isinstance(on_disk_json, str):
        return False
    try:
        activity = require_rust_binding("fleet_decide_attention_inbox_activity")(
            {
                "on_disk_semantic": on_disk_digest
                if isinstance(on_disk_digest, str) and on_disk_digest
                else None,
                "incoming_semantic": digest,
                "raw_revision_changed": True,
                "on_disk_entry_json": on_disk_json
                if isinstance(on_disk_json, str) and on_disk_json
                else None,
                "incoming_entry_json": incoming_json,
            }
        )
    except Exception:
        return False
    return activity == "quiet"


def _adopt_baselines(
    baselines: dict[str, dict[str, Any]],
    current_entries: Sequence[Mapping[str, Any]],
    digests: Mapping[str, str],
    ledger: list[Any],
) -> dict[str, dict[str, Any]]:
    """Record the newest announced-or-adopted semantic digest per ledger row."""
    if not digests:
        return baselines
    surviving = {_dedup_key_of_record(record) for record in ledger}
    surviving.discard(None)
    adopted = dict(baselines)
    for entry in current_entries:
        key = _dedup_key_of_entry(entry)
        digest = digests.get(key) if key is not None else None
        if key is None or digest is None or key not in surviving:
            continue
        revision = _revision_of_entry(entry)
        adopted[key] = {"revision": revision, "digest": digest}
    return adopted


def _prune_baselines(
    baselines: Mapping[str, Mapping[str, Any]],
    ledger: list[Any],
) -> dict[str, dict[str, Any]]:
    """Drop semantic baselines whose ledger row aged out of retention."""
    if not baselines:
        return {}
    surviving = {_dedup_key_of_record(record) for record in ledger}
    surviving.discard(None)
    return {
        key: dict(value)
        for key, value in baselines.items()
        if key in surviving and isinstance(value, Mapping)
    }


def _dedup_key_of_entry(entry: Mapping[str, Any]) -> str | None:
    request_key = entry.get("request_key")
    if not isinstance(request_key, Mapping):
        return None
    return _dedup_key(
        request_key.get("origin_installation_id"),
        request_key.get("request_id"),
    )


def _dedup_key_of_record(record: Any) -> str | None:
    if not isinstance(record, Mapping):
        return None
    return _dedup_key_of_entry(record)


def _dedup_key(origin: object, request_id: object) -> str | None:
    if not isinstance(origin, str) or not origin:
        return None
    if not isinstance(request_id, str) or not request_id:
        return None
    return f"remote-attention:{origin}:{request_id}"


def _revision_of_entry(entry: Mapping[str, Any]) -> int:
    revision = entry.get("revision")
    if isinstance(revision, bool):
        return 0
    if isinstance(revision, int):
        return revision if revision >= 0 else 0
    return 0


def _canonical_entry_json(entry: Mapping[str, Any]) -> str:
    return json.dumps(dict(entry), sort_keys=True, separators=(",", ":"))


def _attention_notices_store_path() -> Path:
    return sase_home() / "fleet" / ATTENTION_NOTICES_FILENAME


def _store_lock(path: Path) -> AbstractContextManager[None]:
    return locked_file(
        path.with_name(f"{path.name}.lock"),
        fcntl.LOCK_EX,
        timeout=ATTENTION_NOTICES_LOCK_TIMEOUT_SECONDS,
    )


def _read_payload(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "schema_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "raw_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "entries": [],
            "baselines": {},
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _AttentionNoticesStoreError(
            "could not read attention notices ledger", path=path
        ) from exc
    if not isinstance(payload, dict):
        raise _AttentionNoticesStoreError(
            "attention notices ledger root must be an object", path=path
        )
    return _normalize_payload(payload, path)


def _normalize_payload(payload: dict[str, Any], path: Path) -> dict[str, Any]:
    version = payload.get("schema_version")
    if version == 1:
        _require_fields(payload, _V1_STORE_FIELDS, path)
        entries = payload.get("entries")
        if not isinstance(entries, list):
            raise _AttentionNoticesStoreError(
                "attention notices ledger entries must be a list", path=path
            )
        return {
            "schema_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "raw_version": 1,
            "entries": copy.deepcopy(entries),
            "baselines": {},
        }
    if version == ATTENTION_NOTICES_SCHEMA_VERSION:
        _require_fields(payload, _V2_STORE_FIELDS, path)
        entries = payload.get("entries")
        if not isinstance(entries, list):
            raise _AttentionNoticesStoreError(
                "attention notices ledger entries must be a list", path=path
            )
        baselines = payload.get("semantic_baselines")
        if not isinstance(baselines, dict):
            raise _AttentionNoticesStoreError(
                "attention notices ledger semantic_baselines must be an object",
                path=path,
            )
        return {
            "schema_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "raw_version": ATTENTION_NOTICES_SCHEMA_VERSION,
            "entries": copy.deepcopy(entries),
            "baselines": copy.deepcopy(baselines),
        }
    raise _AttentionNoticesStoreError(
        f"unsupported attention notices ledger schema_version: {version!r}",
        path=path,
    )


def _require_fields(
    payload: dict[str, Any], fields: frozenset[str], path: Path
) -> None:
    actual = set(payload)
    if actual != fields:
        missing = sorted(fields - actual)
        extra = sorted(actual - fields)
        details = []
        if missing:
            details.append(f"missing {', '.join(missing)}")
        if extra:
            details.append(f"unknown {', '.join(extra)}")
        raise _AttentionNoticesStoreError(
            f"invalid attention notices ledger fields: {'; '.join(details)}",
            path=path,
        )


def _write_payload_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    assert_test_state_write_isolated(path, category="fleet attention notices")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        _fsync_parent(path.parent)
    except OSError as exc:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise _AttentionNoticesStoreError(
            "could not write attention notices ledger", path=path
        ) from exc


def _fsync_parent(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


__all__ = [
    "ATTENTION_NOTICES_FILENAME",
    "ATTENTION_NOTICES_RETENTION_SECONDS",
    "ATTENTION_NOTICES_SCHEMA_VERSION",
    "decide_and_persist_attention_notices",
]
