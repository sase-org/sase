"""Record where captured prompt bytes were already committed.

A pooled prompt file may reach a public agents sidecar only when its exact
bytes are already public. The launch is the best moment to learn that, because
the source checkout is still in the state the bytes were read from. Nothing
here decides policy or touches the network: it records Git facts that the
capture gate (:mod:`sase.agents_sync.prompt_archive.capture_gate`) judges later.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import re

from sase._interruptions import PublicationDrainTimedOut
from sase.core._prompt_artifact_staging_shared import PromptArtifactSourceProvenance

log = logging.getLogger(__name__)

_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]+)?")
_REPO_RE = re.compile(r"[\w.~-]+(?:/[\w.~-]+)+", re.ASCII)


def capture_source_provenance(
    source: Path, captured: Path, sha256: str
) -> PromptArtifactSourceProvenance | None:
    """Return proof that *captured* bytes sit on *source*'s remote default branch.

    Returns ``None`` whenever any part cannot be proven, including when the
    captured bytes no longer match *sha256*. Never raises for an ordinary
    failure, so a launch is never broken by missing provenance.
    """

    try:
        content = captured.read_bytes()
        if hashlib.sha256(content).hexdigest() != sha256:
            return None
        from sase.bead.attachments.provenance import checkout_facts

        facts = checkout_facts(source, content=content)
        if (
            facts is None
            or facts.get("ignored") is not False
            or facts.get("tracked_identical_to_remote") is not True
        ):
            return None
        origin_url = _credential_free_origin(facts.get("origin_url"))
        relpath = facts.get("relpath")
        revision = facts.get("remote_revision")
        if (
            origin_url is None
            or not isinstance(relpath, str)
            or not relpath
            or not isinstance(revision, str)
            or not revision
        ):
            return None
        return PromptArtifactSourceProvenance(
            origin_url=origin_url, relpath=relpath, revision=revision
        )
    except PublicationDrainTimedOut:
        raise
    except Exception:  # noqa: BLE001 - missing provenance only withholds bytes.
        log.debug("Could not record capture provenance for %s", source, exc_info=True)
        return None


def _credential_free_origin(origin_url: object) -> str | None:
    """Return *origin_url* as ``https://host/owner/repo``, or ``None``.

    Userinfo, query strings, and fragments can all carry credentials, so only a
    plain host and repository path survive.
    """

    if not isinstance(origin_url, str):
        return None
    from sase._git_remote import parse_hosted_git_remote

    parsed = parse_hosted_git_remote(origin_url)
    if (
        parsed is None
        or _HOST_RE.fullmatch(parsed.host) is None
        or _REPO_RE.fullmatch(parsed.repo) is None
        or any(part in {".", ".."} for part in parsed.repo.split("/"))
    ):
        return None
    return f"https://{parsed.host}/{parsed.repo}"


__all__ = ["capture_source_provenance"]
