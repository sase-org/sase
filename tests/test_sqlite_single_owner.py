"""One SQLite library per database file: stdlib ``sqlite3`` connection allowlist.

Two independent SQLite copies live in one process (stdlib ``sqlite3`` and the
bundled copy inside ``sase_core_rs``). POSIX advisory locks never conflict
within one process, so opening the same WAL database through both copies
truncates or unlinks ``-shm``/``-wal`` under a live mapping, which causes
SIGBUS crashes and index corruption. Every SQLite file therefore has exactly
one owning library; see the "SQLite ownership" section of
``docs/contribute/rust-backend.md``.

This test AST-scans ``src/sase`` for new ``sqlite3.connect`` call sites
(including ``from sqlite3 import connect`` and ``sqlite3.Connection(...)``
construction) and requires the set of modules containing them to stay equal
to ``ALLOWLIST``. Importing ``sqlite3`` only for exception types or
annotations stays allowed. To open a Rust-owned file from Python, add a
``sase_core_rs`` binding instead of extending this list.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "sase"

# Modules allowed to open a stdlib sqlite3 connection, each mapped to the
# Python-owned database it serves.
ALLOWLIST = {
    "axe.capacity_queue_waits": "capacity_queue_waits.sqlite",
    "history.chat_catalog_provenance.cache": "chats_catalog.sqlite",
    "llm_provider._subprocess_agy": "external agy conversation DBs (read-only)",
    "migration_kit.sqlite_backup": (
        "CLI-only migration backup of arbitrary declared roots "
        "(follow-up: also covers Rust-owned files, see PROPOSED FOLLOW-UP "
        "notes on bead sase-1kk.6)"
    ),
}

# Filenames owned by the Rust core: Python must reach them only through
# sase_core_rs bindings, never through stdlib sqlite3.
# ``beads.db`` is the Rust bead-mutation lock file; Python never opens it
# through stdlib sqlite3 (retired WAL mirror, see sase-1kp / sase-1tc.4).
RUST_OWNED_FILENAME_MARKERS = (
    "agent_artifact_index.sqlite",
    "agent_name_sources.sqlite",
    "index.sqlite",
    "runs.sqlite",
    "metrics.sqlite",
    "footprint.sqlite",
    "bead-read-model",
    "beads.db",
)

_RULE_HELP = (
    "One SQLite library per database file: a WAL database must never be "
    "opened through both stdlib sqlite3 and sase_core_rs in one process "
    "(lost POSIX locks, -shm truncate/unlink, SIGBUS, corruption). "
    "Route new Python access to a Rust-owned file through a sase_core_rs "
    "binding; see docs/contribute/rust-backend.md (SQLite ownership)."
)


def _sqlite_connect_modules() -> set[str]:
    """Return dotted ``sase.<...>`` modules that open a stdlib connection."""
    found: set[str] = set()
    for path in sorted(SRC_ROOT.rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "sqlite3" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        sqlite_aliases = {"sqlite3"}
        connect_names: set[str] = set()
        connection_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "sqlite3":
                        sqlite_aliases.add(alias.asname or "sqlite3")
            elif isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name == "connect":
                        connect_names.add(local)
                    elif alias.name == "Connection":
                        connection_names.add(local)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            opens_connection = False
            if isinstance(func, ast.Attribute) and func.attr == "connect":
                opens_connection = (
                    isinstance(func.value, ast.Name) and func.value.id in sqlite_aliases
                )
            elif isinstance(func, ast.Name) and func.id in connect_names:
                opens_connection = True
            elif isinstance(func, ast.Attribute) and func.attr in connection_names:
                opens_connection = (
                    isinstance(func.value, ast.Name) and func.value.id in sqlite_aliases
                )
            elif isinstance(func, ast.Name) and func.id in connection_names:
                opens_connection = True
            if opens_connection:
                found.add(
                    path.relative_to(SRC_ROOT)
                    .with_suffix("")
                    .as_posix()
                    .replace("/", ".")
                )
                break
    return found


def test_stdlib_sqlite_connections_limited_to_allowlist() -> None:
    found = _sqlite_connect_modules()
    allowed = set(ALLOWLIST)
    extra = sorted(found - allowed)
    missing = sorted(allowed - found)
    assert not extra and not missing, (
        f"{_RULE_HELP} Unexpected stdlib sqlite3 connection sites: {extra}; "
        f"allowlisted modules with no connection site (drop or fix): {missing}."
    )


def test_allowlisted_modules_do_not_name_rust_owned_files() -> None:
    offenders: dict[str, list[str]] = {}
    for module in ALLOWLIST:
        path = SRC_ROOT / Path(*module.split(".")).with_suffix(".py")
        text = path.read_text(encoding="utf-8")
        hits = [m for m in RUST_OWNED_FILENAME_MARKERS if m in text]
        if hits:
            offenders[module] = hits
    assert not offenders, (
        f"{_RULE_HELP} Allowlisted Python-owned modules must not reference "
        f"Rust-owned database files: {offenders}."
    )


def _has_exact_conn_member(source: str) -> bool:
    """Return whether *source* defines or touches an exact ``_conn`` member.

    Matches the retired ``BeadProject._conn`` / ``_conn_cache._conn`` path
    without banning unrelated names by substring (``_connection``,
    ``_connector``, and similar must not fail this guard).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "_conn":
                return True
        elif isinstance(node, ast.Attribute):
            if node.attr == "_conn":
                return True
        elif isinstance(node, ast.Name):
            if node.id == "_conn":
                return True
        elif isinstance(node, ast.arg):
            if node.arg == "_conn":
                return True
    return False


def test_beads_db_has_single_rust_owner() -> None:
    """Bead-store ``beads.db`` is Rust-owned; Python never opens it via SQLite.

    Fails on the retired production mirror, including its indirect path
    through ``init_db``: the old ``BeadProject._conn`` / ``_conn_cache`` /
    ``_close_connection`` / ``_max_local_child_counter`` / ``_next_child_id``
    sites and any ``rebuild_from_jsonl`` / ``init_db(beads.db)`` opener.
    """
    assert "beads.db" in RUST_OWNED_FILENAME_MARKERS
    assert "bead._db_schema" not in ALLOWLIST

    project_text = (SRC_ROOT / "bead" / "project.py").read_text(encoding="utf-8")
    store_text = (SRC_ROOT / "bead" / "_project_store.py").read_text(encoding="utf-8")
    sync_git_paths = sorted((SRC_ROOT / "bead").glob("_sync_git*.py"))
    assert sync_git_paths, "expected the bead git persistence modules"

    for label, text in (
        ("project.py", project_text),
        ("_project_store.py", store_text),
    ):
        assert "import sqlite3" not in text, f"{label} must not import sqlite3"
        assert "_conn_cache" not in text, f"{label} must not keep _conn_cache"
        assert not _has_exact_conn_member(text), f"{label} must not define _conn"
        assert "init_db" not in text, f"{label} must not init a SQLite mirror"
        assert "rebuild_from_jsonl" not in text, f"{label} must not rebuild a mirror"

    from sase.bead._project_store import BeadProjectStoreMixin
    from sase.bead.project import BeadProject

    assert not hasattr(BeadProject, "_conn"), "BeadProject must not expose _conn"
    assert not hasattr(BeadProjectStoreMixin, "_conn"), (
        "BeadProjectStoreMixin must not expose _conn"
    )

    assert "_close_connection" not in store_text
    assert "_max_local_child_counter" not in store_text
    assert "_next_child_id" not in store_text
    assert "export_to_jsonl(self._conn" not in store_text

    for path in sync_git_paths:
        assert "def rebuild_from_jsonl" not in path.read_text(encoding="utf-8"), (
            f"{path.name} must not rebuild a mirror"
        )
    assert "from sase.bead import db" not in store_text
    assert "from sase.bead.jsonl import" not in store_text

    # Production work-plan entry point takes a store path, never a connection.
    work_plan_text = (SRC_ROOT / "bead" / "work_plan.py").read_text(encoding="utf-8")
    assert "sqlite3.Connection" not in work_plan_text
    assert "from sase.bead import db" not in work_plan_text
