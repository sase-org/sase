"""Shared fixtures for agents-sync tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sase.bead.attachments.remote_visibility import set_remote_visibility_prober


@pytest.fixture(autouse=True)
def _verified_private_remotes() -> Iterator[None]:
    """Treat every test remote as verified private, so captures may publish.

    These suites use local bare repositories as sidecar remotes, which the real
    probe can never verify. Privacy-gate tests install their own prober.
    """

    set_remote_visibility_prober(lambda _url: "private")
    yield
    set_remote_visibility_prober(None)
