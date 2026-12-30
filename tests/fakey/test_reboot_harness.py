"""The simulated boot of the restart tests loses nothing that was saved."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from sase.core.process_identity import current_boot_id
from tests.fakey._reboot_harness import _rename_boot

_ROWS = 500

#: Commits rows that only the write-ahead log has, and dies.
_WRITER = """\
import os, sqlite3, sys
path, boot_id, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
database = sqlite3.connect(path)
database.execute("PRAGMA journal_mode = WAL")
database.execute("PRAGMA wal_autocheckpoint = 0")
database.execute("CREATE TABLE agents (number INTEGER, process TEXT)")
for number in range(count):
    with database:
        database.execute(
            "INSERT INTO agents VALUES (?, ?)", (number, f"{boot_id}:{number}")
        )
os._exit(9)
"""


@pytest.mark.parametrize("log_first", [False, True])
def test_a_new_boot_keeps_every_committed_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_first: bool
) -> None:
    path = tmp_path / "index.sqlite"
    label = "00000001-0000-4000-8000-000000000000"
    writer = [sys.executable, "-c", _WRITER, str(path), current_boot_id(), str(_ROWS)]
    assert subprocess.run(writer, check=False).returncode == 9
    assert path.with_name("index.sqlite-wal").stat().st_size

    # The order of a directory is up to the file system.
    walk = Path.rglob
    monkeypatch.setattr(
        Path, "rglob", lambda *args: sorted(walk(*args), reverse=log_first)
    )
    _rename_boot(tmp_path, label)

    database = sqlite3.connect(path)
    rows = database.execute("SELECT * FROM agents ORDER BY number").fetchall()
    database.close()
    assert rows == [(number, f"{label}:{number}") for number in range(_ROWS)]
