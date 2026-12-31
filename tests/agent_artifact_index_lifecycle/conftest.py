from __future__ import annotations

from pathlib import Path

import pytest

from .helpers import DismissalStores, make_stores


@pytest.fixture
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DismissalStores:
    return make_stores(tmp_path, monkeypatch)
