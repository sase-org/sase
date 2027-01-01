"""Private ``SASE_HOME`` trees for the relaunch benchmark.

A home is either generated or copied from a real one. A copy holds only the
stores that a relaunch reads. Every absolute path in it is moved into the copy,
symlinks are left out, and recorded pids are replaced, so nothing in it can
lead back to the real home or to a running agent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3

from tests.perf._relaunch_worker import MARKER

GENERATED_PROJECT = "bench"
DEAD_PID = 999_999_999
_ARTIFACT_FILES = frozenset(
    {"agent_meta.json", "done.json", "waiting.json", "workflow_state.json"}
)
_ROOT_FILES = (
    "agent_name_auto_migration.json",
    "agent_name_registry.json",
    "agent_tribes.json",
    "dismissed_agents.json",
    "machine_name",
    "notifications/notifications.jsonl",
    "notifications/notifications.jsonl.generation",
    "notifications/notifications-archive.jsonl",
)
_DATABASES = ("agent_artifact_index.sqlite", "dismissed_bundles/index.sqlite")
_PID = re.compile(rb'("(?:\w+_)?p(?:id|gid)"\s*:\s*)\d+')
_COPY_WORKERS = min(12, os.cpu_count() or 1)


def new_home(root: Path, *, config_from: Path | None = None) -> Path:
    """Create an empty benchmark home at *root* with its own user config."""
    home = root / "sase-home"
    home.mkdir(parents=True, mode=0o700)
    (home / MARKER).touch()
    config = root / "user-home/.config/sase"
    config.mkdir(parents=True)
    if config_from is None:
        (config / "sase_host.yml").write_text(
            "id:\n  username: bench\n  machine_name: host\n", encoding="utf-8"
        )
        (home / "machine_name").write_text("host\n", encoding="utf-8")
        _write_json(
            home / "agent_name_auto_migration.json",
            {"schema_version": 1, "completed": True, "migrated_count": 0},
        )
    else:
        for path in config_from.glob("sase*.yml"):
            shutil.copyfile(path, config / path.name)
    project = home / "projects/bench"
    project.mkdir(parents=True)
    (project / "bench.sase").write_text("NAME: bench\n\nRUNNING:\n", encoding="utf-8")
    return home


def runs_dir(home: Path, project: str) -> Path:
    """Return where *project* keeps the folders of its agents."""
    return home / "projects" / project / "artifacts/ace-run"


def largest_project(home: Path) -> str:
    """Return the project of *home* with the most run folders.

    Only a project with its own spec file counts, because a cleanup names it.
    """
    names = [
        project.name
        for project in _directories(home / "projects")
        if (project / f"{project.name}.sase").is_file()
    ]
    return max(names, key=lambda name: (run_count(home, name), name))


def run_count(home: Path, project: str) -> int:
    """Return how many run folders *project* has."""
    return sum(
        len(_directories(shard))
        for shard, _artifacts in _project_shards(home / "projects" / project)
    )


def generate_archive(home: Path, *, artifacts: int, bundles: int) -> None:
    """Fill *home* with finished agents and dismissed bundles."""
    runs = runs_dir(home, GENERATED_PROJECT)
    for index in range(artifacts):
        day = 1 + index % 28
        suffix = f"202601{day:02d}{index:06d}"
        run = runs / "202601" / f"{day:02d}" / suffix
        run.mkdir(parents=True)
        name = f"old-{index}"
        _write_json(
            run / "agent_meta.json",
            {"name": name, "workflow_name": name, "model": "bench", "pid": DEAD_PID},
        )
        if index % 6 == 0:
            _write_json(run / "done.json", {"name": name, "outcome": "completed"})
    dismissed = []
    for index in range(bundles):
        suffix = f"202512{1 + index % 28:02d}{index:06d}"
        name = f"gone-{index}"
        path = home / "dismissed_bundles/202512" / f"{suffix}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(
            path,
            {
                "agent_type": "run",
                "cl_name": name,
                "agent_name": name,
                "raw_suffix": suffix,
                "status": "DONE",
                "project_file": str(home / "projects/bench/bench.sase"),
                "start_time": "2025-12-01T00:00:00",
            },
        )
        dismissed.append(["run", name, suffix])
    _write_json(home / "dismissed_agents.json", dismissed)


def copy_home(source: Path, home: Path) -> int:
    """Copy the stores a relaunch reads from *source*; return the file count."""
    source = source.resolve(strict=True)
    if home.resolve().is_relative_to(source):
        raise ValueError(f"{home} is inside the home that would be copied")
    rebase = partial(_copy_tree, source, home)
    with ProcessPoolExecutor(_COPY_WORKERS) as pool:
        databases = [
            pool.submit(_copy_database, source, home, name)
            for name in _DATABASES
            if (source / name).is_file()
        ]
        copied = sum(pool.map(rebase, _shards(source), chunksize=4))
        for database in databases:
            database.result()
    for name in _ROOT_FILES:
        copied += _copy_file(source / name, home / name, source, home)
    for project in _directories(source / "projects"):
        if project.name == "home":
            continue  # it names a real checkout; a launch creates its own
        for path in project.iterdir():
            if path.suffix in {".sase", ".gp"} or path.name == "project.json":
                target = home / "projects" / project.name / path.name
                copied += _copy_file(path, target, source, home)
    _require_contained(source, home)
    return copied


def _shards(source: Path) -> Iterator[tuple[Path, bool]]:
    """Split the archive into directories, and say which hold artifacts."""
    for project in _directories(source / "projects"):
        yield from _project_shards(project)
    for shard in _directories(source / "dismissed_bundles"):
        yield shard, False


def _project_shards(project: Path) -> Iterator[tuple[Path, bool]]:
    for workflow in _directories(project / "artifacts"):
        for shard in _directories(workflow):
            if len(shard.name) == 6:
                yield from ((day, True) for day in _directories(shard))
            else:
                yield shard, True


def _directories(path: Path) -> list[Path]:
    if not path.is_dir() or path.is_symlink():
        return []
    with os.scandir(path) as entries:
        return [
            Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)
        ]


def _copy_tree(source: Path, home: Path, shard: tuple[Path, bool]) -> int:
    root, artifacts = shard
    copied = 0
    for directory, _names, files in os.walk(root):
        target = home / Path(directory).relative_to(source)
        for name in files:
            if name in _ARTIFACT_FILES if artifacts else name.endswith(".json"):
                copied += _copy_file(Path(directory, name), target / name, source, home)
    return copied


def _copy_file(path: Path, target: Path, source: Path, home: Path) -> int:
    try:
        file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return 0  # a symlink, or removed since the walk
    with os.fdopen(file, "rb") as stream:
        stat = os.fstat(stream.fileno())
        data = stream.read()
    data = data.replace(f"{source}/".encode(), f"{home}/".encode())
    data = _PID.sub(rb"\g<1>%d" % DEAD_PID, data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return 1


def _copy_database(source: Path, home: Path, name: str) -> None:
    target = home / name
    target.parent.mkdir(parents=True, exist_ok=True)
    reader = sqlite3.connect(f"file:{source / name}?mode=ro", uri=True)
    writer = sqlite3.connect(target)
    try:
        reader.backup(writer)
        for table, columns in _columns(writer).items():
            # One pass per table: the largest one holds hundreds of megabytes.
            moved = ", ".join(
                f'"{column}" = CASE typeof("{column}") WHEN \'text\' '
                f'THEN replace("{column}", :old, :new) ELSE "{column}" END'
                for column in columns
            )
            writer.execute(
                f'UPDATE "{table}" SET {moved} WHERE {_names_path(columns)}',
                {"old": f"{source}/", "new": f"{home}/"},
            )
        writer.commit()
    finally:
        reader.close()
        writer.close()


def _columns(connection: sqlite3.Connection) -> dict[str, list[str]]:
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {
        table: [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
        for (table,) in tables
    }


def _names_path(columns: list[str]) -> str:
    """Return the condition that any of *columns* holds the path ``:old``."""
    return " OR ".join(
        f'(typeof("{column}") = \'text\' AND instr("{column}", :old))'
        for column in columns
    )


def _require_contained(source: Path, home: Path) -> None:
    """Refuse a copy that still points at *source* or leaves *home*."""
    needle = f"{source}/"
    for directory, names, files in os.walk(home):
        for name in (*names, *files):
            if os.path.islink(os.path.join(directory, name)):
                raise RuntimeError(f"symlink in the copy: {directory}/{name}")
    for name in _ROOT_FILES:
        path = home / name
        if path.is_file() and needle in path.read_text(encoding="utf-8"):
            raise RuntimeError(f"{path} still points at {source}")
    for name in _DATABASES:
        if not (home / name).is_file():
            continue
        connection = sqlite3.connect(home / name)
        try:
            for table, columns in _columns(connection).items():
                if connection.execute(
                    f'SELECT 1 FROM "{table}" WHERE {_names_path(columns)} LIMIT 1',
                    {"old": needle},
                ).fetchone():
                    raise RuntimeError(f"{name}: {table} still points at {source}")
        finally:
            connection.close()


def has_verified_projection(home: Path) -> bool:
    """Return whether the copied index has a start that small updates can use."""
    index = home / "agent_artifact_index.sqlite"
    if not index.is_file():
        return False
    connection = sqlite3.connect(index)
    try:
        row = connection.execute(
            "SELECT 1 FROM meta WHERE key = 'dismissal_baseline'"
        ).fetchone()
        return row is not None
    finally:
        connection.close()


def reset_to_first_use(home: Path) -> None:
    """Put *home* in the state of a machine that has just been upgraded.

    There is no source cache, the registry is from the previous version, the
    projection has no verified start, and no file is in the page cache.
    """
    for path in home.glob("agent_name_sources.sqlite*"):
        path.unlink()
    registry = home / "agent_name_registry.json"
    if registry.is_file():
        data = json.loads(registry.read_text(encoding="utf-8"))
        _write_json(registry, {**data, "scan_version": 0})
    index = sqlite3.connect(home / "agent_artifact_index.sqlite")
    try:
        index.execute(
            "DELETE FROM meta WHERE key IN "
            "('dismissal_baseline', 'dismissed_projection')"
        )
        index.commit()
    finally:
        index.close()
    drop_page_cache(home)


def drop_page_cache(home: Path) -> None:
    """Drop this home's files, and only those, from the page cache."""
    os.sync()
    shards = [path for path, _artifacts in _shards(home)]
    with ProcessPoolExecutor(_COPY_WORKERS) as pool:
        list(pool.map(_drop_tree, shards, chunksize=4))
    _drop_files(path for path in home.iterdir() if path.is_file())
    _drop_files((home / "dismissed_bundles").glob("*"))


def _drop_tree(root: Path) -> None:
    _drop_files(
        Path(directory, name)
        for directory, _names, files in os.walk(root)
        for name in files
    )


def _drop_files(paths: Iterable[Path]) -> None:
    drop: Callable[..., None] | None = getattr(os, "posix_fadvise", None)
    if drop is None:
        return
    for path in paths:
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            drop(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")
