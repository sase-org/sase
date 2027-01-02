"""Anonymous remote-visibility probe for attachment provenance.

A remote is public iff an unauthenticated smart-HTTP
``GET <https-url>/info/refs?service=git-upload-pack`` succeeds. The probe
runs with no credentials, no netrc, and a three-second timeout. Results
cache under the SASE home: public for 24 h, private for 1 h, unknown not
at all. Any uncertainty resolves to ``unknown``, which callers must read as
"not verified" for both answers: an unverified source is not public, and an
unverified destination is not private. HTTP 403 is uncertain, because a rate
limit or a proxy returns it for public repositories too.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from collections.abc import Callable

from sase._interruptions import PublicationDrainTimedOut

_PUBLIC_TTL_SECONDS = 24 * 3600
_PRIVATE_TTL_SECONDS = 3600
# Statuses a hosted server gives for a repository anonymous readers cannot see.
_PRIVATE_STATUSES = (401, 404)

# Several probes can finish at once, and each rewrites the whole cache file.
_CACHE_WRITE_LOCK = threading.Lock()

_PROBER: Callable[[str], str] | None = None


def set_remote_visibility_prober(
    prober: Callable[[str], str] | None,
) -> None:
    """Inject a fake ``origin_url -> visibility`` prober (tests only)."""
    global _PROBER
    _PROBER = prober


def resolve_remote_visibility(
    origin_url: str | None,
    *,
    refresh: bool = False,
) -> str:
    """Return ``public`` | ``private`` | ``unknown`` for *origin_url*.

    When *refresh* is true, bypass cached reads for this URL, rerun the
    anonymous probe, and update the cache only on a definitive result.
    """
    if not origin_url or not origin_url.strip():
        return "unknown"
    if _PROBER is not None:
        try:
            result = _PROBER(origin_url)
        except PublicationDrainTimedOut:
            raise
        except Exception:
            return "unknown"
        return result if result in ("public", "private", "unknown") else "unknown"
    from sase._git_remote import parse_hosted_git_remote

    parsed = parse_hosted_git_remote(origin_url)
    if parsed is None:
        return "unknown"
    https_url = f"https://{parsed.host}/{parsed.repo}/info/refs?service=git-upload-pack"
    if not refresh:
        cached = _read_cache(https_url)
        if cached is not None:
            return cached
    visibility = _probe_https(https_url)
    _write_cache(https_url, visibility)
    return visibility


def _probe_https(url: str) -> str:
    """Probe one smart-HTTP URL without credentials; unknown on any doubt."""
    try:
        opener = urllib.request.build_opener(
            urllib.request.HTTPHandler(),
            urllib.request.HTTPSHandler(),
        )
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "sase-attachment-probe"},
            unverifiable=False,
        )
        with opener.open(request, timeout=3) as response:
            status = int(getattr(response, "status", 200) or 200)
            content_type = str(
                response.headers.get("Content-Type", "")
                if hasattr(response, "headers")
                else ""
            )
            if status == 200 and (
                "application/x-git-upload-pack-advertisement" in content_type
            ):
                return "public"
            return "private" if status in _PRIVATE_STATUSES else "unknown"
    except urllib.error.HTTPError as exc:
        return "private" if exc.code in _PRIVATE_STATUSES else "unknown"
    except PublicationDrainTimedOut:
        raise
    except urllib.error.URLError as exc:
        # urllib wraps every OSError, including a drain deadline that expired
        # during the probe.
        if isinstance(exc.reason, PublicationDrainTimedOut):
            raise exc.reason from exc
        return "unknown"
    except Exception:
        return "unknown"


def _cache_path() -> Path:
    from sase.core.paths import sase_home

    return sase_home() / "remote_visibility_cache.json"


def _read_cache(url: str) -> str | None:
    try:
        raw = _cache_path().read_text(encoding="utf-8")
        data = json.loads(raw)
    except PublicationDrainTimedOut:
        raise
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    entry = data.get(url)
    if not isinstance(entry, dict):
        return None
    visibility = entry.get("visibility")
    expires_at = entry.get("expires_at")
    if visibility not in ("public", "private"):
        return None
    if not isinstance(expires_at, (int, float)):
        return None
    if time.time() >= float(expires_at):
        return None
    return str(visibility)


def _write_cache(url: str, visibility: str) -> None:
    if visibility == "unknown":
        return
    ttl = _PUBLIC_TTL_SECONDS if visibility == "public" else _PRIVATE_TTL_SECONDS
    try:
        with _CACHE_WRITE_LOCK:
            path = _cache_path()
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except PublicationDrainTimedOut:
                raise
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            data[url] = {"visibility": visibility, "expires_at": time.time() + ttl}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
    except PublicationDrainTimedOut:
        raise
    except Exception:
        pass


__all__ = [
    "resolve_remote_visibility",
    "set_remote_visibility_prober",
]
