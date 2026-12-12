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
