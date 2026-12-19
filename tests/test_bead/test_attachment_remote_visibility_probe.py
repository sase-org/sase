"""The anonymous visibility probe's answers for ambiguous servers."""

from __future__ import annotations

from collections.abc import Callable
import email.message
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.bead.attachments import remote_visibility

ORIGIN = "git@github.com:example/widgets.git"


@pytest.fixture
def answer_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Exception], None]:
    """Make every probe request fail with the given exception."""

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(remote_visibility, "_PROBER", None)

    def install(error: Exception) -> None:
        class Opener:
            def open(self, *_args: object, **_kwargs: object) -> None:
                raise error

        monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: Opener())

    return install


def _http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://github.com", status, "", email.message.Message(), None
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "private"), (404, "private"), (403, "unknown"), (429, "unknown")],
)
def test_only_a_definite_refusal_means_private(
    answer_with: Callable[[Exception], None], status: int, expected: str
) -> None:
    """403 also means a rate limit or a proxy, and "private" permits publishing."""

    answer_with(_http_error(status))

    assert remote_visibility.resolve_remote_visibility(ORIGIN) == expected


def test_an_uncertain_answer_is_not_cached(
    answer_with: Callable[[Exception], None],
) -> None:
    answer_with(_http_error(403))
    remote_visibility.resolve_remote_visibility(ORIGIN)
    answer_with(_http_error(404))

    assert remote_visibility.resolve_remote_visibility(ORIGIN) == "private"


def test_an_expired_drain_deadline_escapes_the_probe(
    answer_with: Callable[[Exception], None],
) -> None:
    answer_with(urllib.error.URLError(PublicationDrainTimedOut()))

    with pytest.raises(PublicationDrainTimedOut):
        remote_visibility.resolve_remote_visibility(ORIGIN)


def test_refresh_bypasses_private_cache_and_updates_only_target_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import time

    state = tmp_path / "state"
    monkeypatch.setenv("SASE_HOME", str(state))
    monkeypatch.setattr(remote_visibility, "_PROBER", None)

    target_probe = (
        "https://github.com/example/widgets/info/refs?service=git-upload-pack"
    )
    other_probe = "https://github.com/example/other/info/refs?service=git-upload-pack"
    cache_file = state / "remote_visibility_cache.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps(
            {
                target_probe: {
                    "visibility": "private",
                    "expires_at": time.time() + 1800,
                },
                other_probe: {
                    "visibility": "private",
                    "expires_at": time.time() + 1800,
                },
            }
        ),
        encoding="utf-8",
    )

    # Normal calls continue serving the cached negative entry without probing.
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *_args: pytest.fail("non-refresh read must use valid cache"),
    )
    assert remote_visibility.resolve_remote_visibility(ORIGIN) == "private"

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "application/x-git-upload-pack-advertisement"}

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class FakeOpener:
        def open(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: FakeOpener())
    assert remote_visibility.resolve_remote_visibility(ORIGIN, refresh=True) == "public"

    # Refreshed definitive entry persists for later non-refresh calls without purging others.
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *_args: pytest.fail("refreshed cache must serve subsequent reads"),
    )
    assert remote_visibility.resolve_remote_visibility(ORIGIN) == "public"
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cached[target_probe]["visibility"] == "public"
    assert cached[other_probe]["visibility"] == "private"


def test_refresh_unknown_fails_closed_even_with_cached_public(
    answer_with: Callable[[Exception], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import time

    target_probe = (
        "https://github.com/example/widgets/info/refs?service=git-upload-pack"
    )
    cache_file = tmp_path / "state" / "remote_visibility_cache.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps(
            {
                target_probe: {
                    "visibility": "public",
                    "expires_at": time.time() + 3600,
                }
            }
        ),
        encoding="utf-8",
    )
    answer_with(_http_error(403))

    assert (
        remote_visibility.resolve_remote_visibility(ORIGIN, refresh=True) == "unknown"
    )
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cached[target_probe]["visibility"] == "public"


def test_refresh_preserves_prober_injection_and_drain_timeout(
    answer_with: Callable[[Exception], None],
) -> None:
    remote_visibility.set_remote_visibility_prober(lambda _url: "public")
    try:
        assert (
            remote_visibility.resolve_remote_visibility(ORIGIN, refresh=True)
            == "public"
        )
    finally:
        remote_visibility.set_remote_visibility_prober(None)

    answer_with(urllib.error.URLError(PublicationDrainTimedOut()))
    with pytest.raises(PublicationDrainTimedOut):
        remote_visibility.resolve_remote_visibility(ORIGIN, refresh=True)
