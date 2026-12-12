"""Decide whether pooled prompt captures may enter the agents sidecar.

A launch copies every referenced local file into a workspace pool, and
publication copies pooled bytes into a sidecar that is often a public
repository. Pooled bytes publish only when the sidecar is *verified* private,
or when the same bytes are already public somewhere else. Everything else,
including anything that cannot be verified, stays on this machine.

Python only gathers facts here; the rule table is
``prompt_capture_audience_decision`` in sase-core. The gate runs twice:

1. :func:`~sase.agents_sync.prompt_archive.protection.filter_publishable_pool_records`
   decides from the manifest row, then records why it accepted public bytes.
2. The commit barriers see only an object's digest, so they decide again from
   that private record.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
from typing import Any

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.git import GitRunner
from sase.agents_sync.prompt_archive.archive_objects import ARCHIVE_OBJECT_ROOT
from sase.agents_sync.prompt_archive.private_store import (
    private_project_directory,
    validated_object_digest,
    write_private_json,
)
from sase.core.prompt_artifact_staging import PromptArtifactRecord

log = logging.getLogger(__name__)

PRIVATE_EVIDENCE_DIRECTORY = "prompt-capture-evidence"
_EVIDENCE_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class CaptureVerdict:
    """One capture's decision. ``reason`` never carries a path or a value.

    ``evidence`` is set only when already-public bytes are why it may publish.
    """

    publishable: bool
    reason: str
    evidence: _CaptureEvidence | None = None


@dataclass(frozen=True, slots=True)
class _CaptureEvidence:
    """Where one capture's bytes are already committed."""

    source_path: str
    origin_url: str
    relpath: str
    revision: str


_UNAVAILABLE = CaptureVerdict(False, "capture policy could not be evaluated")


class CaptureGate:
    """Gate captures bound for one sidecar remote.

    Visibility answers are remembered for the life of the gate, so an offline
    probe costs one timeout per repository and not one per file.
    """

    def __init__(self, destination_url: str | None) -> None:
        self._destination_url = destination_url
        self._visibility_by_url: dict[str | None, str] = {}

    def decide_record(
        self, record: PromptArtifactRecord, pooled: Path
    ) -> CaptureVerdict:
        """Decide one manifest row whose bytes sit at *pooled*.

        A row without recorded provenance, such as one pooled by an older
        sase, gets one chance to prove its bytes are public right now.
        """

        if self.destination_is_private():
            return self._decide(None)
        source_path = record.get("source_path")
        sha256 = record.get("sha256")
        if not isinstance(source_path, str) or not source_path:
            return self._decide(None)
        provenance: object = record.get("source_provenance")
        if provenance is None and isinstance(sha256, str):
            from sase.core.prompt_capture_provenance import capture_source_provenance

            provenance = capture_source_provenance(Path(source_path), pooled, sha256)
        return self._decide(source_path, _evidence(source_path, provenance))

    def decide_object(self, project_key: str, sha256: str) -> CaptureVerdict:
        """Decide one archive object from its private acceptance record."""

        if self.destination_is_private():
            return self._decide(None)
        evidence = _read_capture_evidence(project_key, sha256)
        return self._decide(
            None if evidence is None else evidence.source_path, evidence
        )

    def destination_is_private(self) -> bool:
        """Return whether the sidecar remote is verified private."""

        return self._visibility(self._destination_url) == "private"

    def _visibility(self, url: str | None) -> str:
        if url not in self._visibility_by_url:
            from sase.bead.attachments.remote_visibility import (
                resolve_remote_visibility,
            )

            try:
                visibility = resolve_remote_visibility(url)
            except PublicationDrainTimedOut:
                raise
            except Exception:  # noqa: BLE001 - an unprobed remote is unverified.
                visibility = "unknown"
            self._visibility_by_url[url] = visibility
        return self._visibility_by_url[url]

    def _decide(
        self, source_path: str | None, evidence: _CaptureEvidence | None = None
    ) -> CaptureVerdict:
        try:
            from sase.bead.config import get_attachment_sensitive_patterns
            from sase.core.paths import sase_home
            from sase.core.rust import require_rust_binding

            decision = require_rust_binding("prompt_capture_audience_decision")(
                {
                    "destination_visibility": self._visibility(self._destination_url),
                    "path": source_path,
                    "home": str(Path.home().resolve()),
                    "sase_home": str(sase_home().resolve()),
                    "extra_sensitive_patterns": get_attachment_sensitive_patterns(),
                    "checkout": (
                        None
                        if evidence is None
                        else {
                            "root": "",
                            "remote_visibility": self._visibility(evidence.origin_url),
                            "ignored": False,
                            "tracked_identical_to_remote": True,
                        }
                    ),
                }
            )
            publishable = decision["publishable"] is True
            return CaptureVerdict(
                publishable,
                str(decision["reason"]),
                evidence if publishable else None,
            )
        except PublicationDrainTimedOut:
            raise
        except Exception:  # noqa: BLE001 - an unmade decision never publishes.
            log.debug("Could not decide a prompt capture", exc_info=True)
            return _UNAVAILABLE


def record_capture_evidence(
    project_key: str, sha256: str, evidence: _CaptureEvidence
) -> bool:
    """Privately record why *sha256* was accepted; return whether it stuck.

    The record names a local source path, so it lives only in owner-only
    storage and never enters a sidecar.
    """

    try:
        digest = validated_object_digest(sha256)
        write_private_json(
            _evidence_path(project_key, digest),
            {
                "schema_version": _EVIDENCE_SCHEMA_VERSION,
                "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "sha256": digest,
                "source_path": evidence.source_path,
                "origin_url": evidence.origin_url,
                "relpath": evidence.relpath,
                "revision": evidence.revision,
            },
        )
    except PublicationDrainTimedOut:
        raise
    except (OSError, ValueError):
        log.debug("Could not record prompt capture evidence", exc_info=True)
        return False
    return True


def upstream_archive_objects(repo: Path, git_runner: GitRunner) -> frozenset[str]:
    """Return the archive object paths the sidecar's upstream already tracks.

    Reads only the local remote-tracking branch. Any failure returns an empty
    set, so an unreadable upstream never lets an object through.
    """

    listed = git_runner(
        repo,
        [
            "ls-tree",
            "-r",
            "-z",
            "--name-only",
            "@{upstream}",
            "--",
            ARCHIVE_OBJECT_ROOT,
        ],
        op="agents_sync.capture_gate_upstream_objects",
    )
    if listed.returncode != 0:
        return frozenset()
    return frozenset(path for path in listed.stdout.split("\0") if path)


def _evidence_path(project_key: str, digest: str) -> Path:
    directory = private_project_directory(PRIVATE_EVIDENCE_DIRECTORY, project_key)
    return directory / f"{digest}.json"


def _read_capture_evidence(project_key: str, sha256: str) -> _CaptureEvidence | None:
    try:
        digest = validated_object_digest(sha256)
        path = _evidence_path(project_key, digest)
        if path.is_symlink() or not path.is_file():
            return None
        payload: Any = json.loads(path.read_text(encoding="utf-8"))
    except PublicationDrainTimedOut:
        raise
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != _EVIDENCE_SCHEMA_VERSION
        or payload.get("sha256") != digest
    ):
        return None
    source_path = payload.get("source_path")
    if not isinstance(source_path, str) or not source_path:
        return None
    return _evidence(source_path, payload)


def _evidence(source_path: str, provenance: object) -> _CaptureEvidence | None:
    if not isinstance(provenance, Mapping):
        return None
    fields = [provenance.get(key) for key in ("origin_url", "relpath", "revision")]
    if not all(isinstance(value, str) and value for value in fields):
        return None
    origin_url, relpath, revision = (str(value) for value in fields)
    return _CaptureEvidence(source_path, origin_url, relpath, revision)


__all__ = [
    "PRIVATE_EVIDENCE_DIRECTORY",
    "CaptureGate",
    "CaptureVerdict",
    "record_capture_evidence",
    "upstream_archive_objects",
]
