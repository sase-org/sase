"""Concurrent regression tests for the four colliding atomic writers.

Covers SDD store records, commit checkpoints, declaration JSON, and file-hook
batches, plus the shared text/JSON helpers. Synchronized tests pause two
threads at the real replacement boundary; stress tests drive two processes and
four threads per writer.
"""

from __future__ import annotations

import dataclasses
import json
import multiprocessing
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.core.atomic_json import write_json_value_atomic, write_text_atomic
from sase.finalizers.declaration_store import write_json_atomic as decl_write_json
from sase.file_hooks.runner import _atomic_write_json as hook_write_json
from sase.sdd._store_records import _record_cache as _sdd_cache
from sase.sdd.store import write_sdd_store_record
from sase.workflows.commit.checkpoint import CommitCheckpoint, checkpoint_save

SEED_TEXT = "seed-target"
FIXED_PROBED_AT = "2026-01-01T00:00:00+00:00"
FIXED_CREATED_AT = 1_700_000_000.0


def _sdd_record(tag: str) -> dict[str, Any]:
    return {
        "storage": "separate_repo",
        "provider": "github",
        "repo": f"owner/repo--sdd-{tag}",
        "remote_url": f"git@github.com:owner/repo--sdd-{tag}.git",
        "discovery": "found",
        "probed_at": FIXED_PROBED_AT,
    }


def _checkpoint(tag: str) -> CommitCheckpoint:
    return CommitCheckpoint(
        method="create_commit",
        payload={"tag": tag},
        cwd="/tmp/work",
        created_at=FIXED_CREATED_AT,
    )


def _decl_payload(tag: str) -> dict[str, Any]:
    return {"tag": tag, "writer": "declaration"}


def _hook_payload(tag: str) -> dict[str, Any]:
    return {"schema_version": 1, "tag": tag, "runs": []}


def _sdd_target(primary: Path) -> Path:
    from sase.sdd._store_types import SDD_STORE_RECORD_FILENAME

    return primary / ".sase" / SDD_STORE_RECORD_FILENAME


# ---------------------------------------------------------------------------
# Synchronized overlap: pause both threads at os.replace / Path.replace.
# ---------------------------------------------------------------------------


def _is_target(dst: object, target: Path) -> bool:
    try:
        return Path(str(dst)) == target
    except Exception:
        return False


@pytest.mark.parametrize(
    "kind",
    ["sdd", "checkpoint", "declaration", "file_hook", "shared_text", "shared_json"],
)
def test_synchronized_overlap_keeps_both_temps(tmp_path: Path, kind: str) -> None:
    """Two threads paused at the replace boundary must hold distinct temps."""
    _sdd_cache.clear()
    target: Path
    primary: Path | None = None
    if kind == "sdd":
        primary = tmp_path / "primary"
        primary.mkdir()
        target = _sdd_target(primary)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old-sdd", encoding="utf-8")
        seed_bytes = b"old-sdd"
    elif kind == "checkpoint":
        target = tmp_path / "commit_state.json"
        target.write_text("old-checkpoint", encoding="utf-8")
        seed_bytes = b"old-checkpoint"
    elif kind == "declaration":
        target = tmp_path / "decl.json"
        target.write_text("old-decl", encoding="utf-8")
        seed_bytes = b"old-decl"
    elif kind == "file_hook":
        target = tmp_path / "batch.json"
        target.write_text("old-hook", encoding="utf-8")
        seed_bytes = b"old-hook"
    elif kind == "shared_text":
        target = tmp_path / "shared.txt"
        target.write_text("old-shared", encoding="utf-8")
        seed_bytes = b"old-shared"
    else:
        target = tmp_path / "shared.json"
        target.write_text('{"seed": true}', encoding="utf-8")
        seed_bytes = b'{"seed": true}'

    tags = [f"{kind}-a", f"{kind}-b"]

    def _expected(tag: str) -> bytes:
        if kind == "sdd":
            assert primary is not None
            from sase.sdd._store_records import (
                _coerce_sdd_store_record,
                _record_to_json,
            )

            rec = _coerce_sdd_store_record(_sdd_record(tag))
            return (
                json.dumps(_record_to_json(rec), indent=2, sort_keys=True) + "\n"
            ).encode()
        if kind == "checkpoint":
            return json.dumps(dataclasses.asdict(_checkpoint(tag))).encode()
        if kind == "declaration":
            return (
                json.dumps(_decl_payload(tag), indent=2, sort_keys=True) + "\n"
            ).encode()
        if kind == "file_hook":
            return (
                json.dumps(_hook_payload(tag), indent=2, sort_keys=True) + "\n"
            ).encode()
        if kind == "shared_text":
            return f"payload-{tag}".encode()
        return json.dumps({"tag": tag}, indent=2, sort_keys=True).encode()

    expected = {tag: _expected(tag) for tag in tags}

    real_os_replace = os.replace
    real_path_replace = Path.replace
    arrivals: list[tuple[str, bytes]] = []
    lock = threading.Lock()
    release = threading.Event()
    errors: list[BaseException] = []
    returns: list[Any] = []

    def fake_os_replace(src: Any, dst: Any) -> None:
        if _is_target(dst, target):
            with lock:
                arrivals.append((str(src), Path(str(src)).read_bytes()))
            assert release.wait(timeout=10), "timed out at replace boundary"
            real_os_replace(src, dst)
            return None
        real_os_replace(src, dst)
        return None

    def fake_path_replace(self: Path, dst: Any) -> Path:
        if _is_target(dst, target):
            with lock:
                arrivals.append((str(self), Path(str(self)).read_bytes()))
            assert release.wait(timeout=10), "timed out at replace boundary"
            return real_path_replace(self, dst)
        return real_path_replace(self, dst)

    def _write(tag: str) -> Any:
        if kind == "sdd":
            assert primary is not None
            return write_sdd_store_record(primary, _sdd_record(tag))
        if kind == "checkpoint":
            return checkpoint_save(_checkpoint(tag), str(target))
        if kind == "declaration":
            decl_write_json(target, _decl_payload(tag))
            return None
        if kind == "file_hook":
            hook_write_json(target, _hook_payload(tag))
            return None
        if kind == "shared_text":
            write_text_atomic(target, f"payload-{tag}")
            return None
        write_json_value_atomic(target, {"tag": tag})
        return None

    def _worker(tag: str) -> None:
        try:
            returns.append(_write(tag))
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    with (
        patch.object(os, "replace", side_effect=fake_os_replace),
        patch.object(Path, "replace", autospec=True, side_effect=fake_path_replace),
        patch.object(time, "time_ns", return_value=12345),
    ):
        threads = [threading.Thread(target=_worker, args=(tag,)) for tag in tags]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 10
        while len(arrivals) < 2 and time.monotonic() < deadline:
            time.sleep(0)
        assert len(arrivals) == 2, (
            f"workers did not reach replace: {arrivals!r} errors={errors!r}"
        )
        srcs = [src for src, _ in arrivals]
        assert srcs[0] != srcs[1], f"temp collision: {srcs!r}"
        for src, content in arrivals:
            assert Path(src).parent == target.parent
            assert Path(src).name.startswith(f".{target.name}.")
            assert Path(src).name.endswith(".tmp")
        assert sorted(content for _, content in arrivals) == sorted(expected.values())
        assert target.read_bytes() == seed_bytes, "target changed before release"
        release.set()
        for thread in threads:
            thread.join(timeout=10)
        assert not any(t.is_alive() for t in threads), "worker hung"
    assert errors == [], f"worker errors: {errors!r}"
    assert len(returns) == 2
    if kind == "checkpoint":
        assert returns == [str(target), str(target)]
    # Last-writer-wins: target is exactly one winner, never mixed.
    assert target.read_bytes() in set(expected.values())
    leftovers = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], f"leaked temps: {leftovers!r}"
    _sdd_cache.clear()


# ---------------------------------------------------------------------------
# Stress: top-level spawn workers + threaded workers.
# ---------------------------------------------------------------------------


def _sdd_process_worker(
    target_parent: str, worker_id: int, iters: int, start_evt: Any
) -> None:
    from sase.sdd.store import write_sdd_store_record as _write

    assert start_evt.wait(timeout=10), "start barrier timeout"
    for i in range(iters):
        _write(target_parent, _sdd_record(f"p{worker_id}-{i}"))


def _checkpoint_process_worker(
    target: str, worker_id: int, iters: int, start_evt: Any
) -> None:
    from sase.workflows.commit.checkpoint import CommitCheckpoint as _CP
    from sase.workflows.commit.checkpoint import checkpoint_save as _save

    assert start_evt.wait(timeout=10), "start barrier timeout"
    for i in range(iters):
        cp = _CP(
            method="create_commit",
            payload={"tag": f"p{worker_id}-{i}"},
            cwd="/tmp/work",
            created_at=FIXED_CREATED_AT,
        )
        result = _save(cp, target)
        assert result == target, f"dropped checkpoint save: {result!r}"


def _declaration_process_worker(
    target: str, worker_id: int, iters: int, start_evt: Any
) -> None:
    import json as _json
    from pathlib import Path as _Path

    from sase.finalizers.declaration_store import write_json_atomic as _write

    assert start_evt.wait(timeout=10), "start barrier timeout"
    for i in range(iters):
        _write(_Path(target), {"tag": f"p{worker_id}-{i}", "writer": "declaration"})


def _hook_process_worker(
    target: str, worker_id: int, iters: int, start_evt: Any
) -> None:
    from pathlib import Path as _Path

    from sase.file_hooks.runner import _atomic_write_json as _write

    assert start_evt.wait(timeout=10), "start barrier timeout"
    for i in range(iters):
        _write(
            _Path(target), {"schema_version": 1, "tag": f"p{worker_id}-{i}", "runs": []}
        )


_PROCESS_WORKERS = {
    "sdd": _sdd_process_worker,
    "checkpoint": _checkpoint_process_worker,
    "declaration": _declaration_process_worker,
    "file_hook": _hook_process_worker,
}


def _expected_payloads(kind: str, workers: int, iters: int) -> set[str]:
    out: set[str] = set()
    for wid in range(workers):
        for i in range(iters):
            tag = f"p{wid}-{i}" if workers == 2 else f"t{wid}-{i}"
            if kind == "sdd":
                continue  # SDD payloads carry timestamps; validated separately
            if kind == "checkpoint":
                payload = {"tag": tag}
                out.add(json.dumps(payload, sort_keys=True))
            elif kind == "declaration":
                out.add(
                    json.dumps({"tag": tag, "writer": "declaration"}, sort_keys=True)
                )
            else:
                out.add(
                    json.dumps(
                        {"schema_version": 1, "tag": tag, "runs": []}, sort_keys=True
                    )
                )
    return out


def _parse_target(kind: str, raw: bytes) -> str:
    data = json.loads(raw.decode("utf-8"))
    if kind == "sdd":
        assert isinstance(data, dict) and data.get("storage") == "separate_repo"
        return json.dumps({"repo": data.get("repo")}, sort_keys=True)
    if kind == "checkpoint":
        assert isinstance(data, dict) and "payload" in data
        return json.dumps(data["payload"], sort_keys=True)
    assert isinstance(data, dict) and "tag" in data
    if kind == "declaration":
        return json.dumps({"tag": data["tag"], "writer": "declaration"}, sort_keys=True)
    return json.dumps(
        {"schema_version": 1, "tag": data["tag"], "runs": []}, sort_keys=True
    )


@pytest.mark.parametrize("kind", ["sdd", "checkpoint", "declaration", "file_hook"])
@pytest.mark.parametrize("mode", ["process", "thread"])
@pytest.mark.parametrize("iters", [5, pytest.param(300, marks=pytest.mark.slow)])
def test_stress_writers_no_loss_no_partial(
    tmp_path: Path, kind: str, mode: str, iters: int
) -> None:
    """Concurrent writers must never lose, corrupt, or leak a save."""
    _sdd_cache.clear()
    if kind == "sdd":
        primary = tmp_path / "primary"
        primary.mkdir()
        target = _sdd_target(primary)
        target.parent.mkdir(parents=True, exist_ok=True)
        write_sdd_store_record(primary, _sdd_record("seed"))
        dest_arg = str(primary)
    else:
        target = tmp_path / f"{kind}.json"
        if kind == "checkpoint":
            checkpoint_save(_checkpoint("seed"), str(target))
        elif kind == "declaration":
            decl_write_json(target, _decl_payload("seed"))
        else:
            hook_write_json(target, _hook_payload("seed"))
        dest_arg = str(target)
    seed_raw = target.read_bytes()
    # Seed must parse.
    _parse_target(kind, seed_raw)

    workers = 2 if mode == "process" else 4
    tag_prefix = "p" if mode == "process" else "t"

    def _thread_payload(wid: int, i: int) -> str:
        return f"{tag_prefix}{wid}-{i}"

    errors: list[BaseException] = []
    checkpoint_returns: list[Any] = []
    stop_reader = threading.Event()
    invalid_reads: list[str] = []

    def _reader() -> None:
        while not stop_reader.is_set():
            try:
                raw = target.read_bytes()
            except OSError:
                continue
            try:
                _parse_target(kind, raw)
            except Exception as exc:  # noqa: BLE001 - collected
                invalid_reads.append(f"{exc!r}: {raw[:200]!r}")
            time.sleep(0)

    def _write_one(tag: str) -> None:
        if kind == "sdd":
            assert isinstance(primary, Path)
            write_sdd_store_record(primary, _sdd_record(tag))
        elif kind == "checkpoint":
            result = checkpoint_save(_checkpoint(tag), str(target))
            checkpoint_returns.append(result)
            assert result == str(target), f"checkpoint dropped save: {result!r}"
        elif kind == "declaration":
            decl_write_json(target, _decl_payload(tag))
        else:
            hook_write_json(target, _hook_payload(tag))

    if mode == "thread":
        barrier = threading.Barrier(workers)

        def _thread_worker(wid: int) -> None:
            try:
                barrier.wait(timeout=10)
                for i in range(iters):
                    _write_one(_thread_payload(wid, i))
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        reader = threading.Thread(target=_reader)
        reader.start()
        try:
            threads = [
                threading.Thread(target=_thread_worker, args=(wid,))
                for wid in range(workers)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)
                assert not thread.is_alive(), "thread worker hung"
        finally:
            stop_reader.set()
            reader.join(timeout=10)
        assert errors == [], f"thread errors: {errors!r}"
        if kind == "checkpoint":
            assert len(checkpoint_returns) == workers * iters
            assert all(r == str(target) for r in checkpoint_returns)
    else:
        ctx = multiprocessing.get_context("spawn")
        start_evt = ctx.Event()
        worker_fn = _PROCESS_WORKERS[kind]
        procs = [
            ctx.Process(target=worker_fn, args=(dest_arg, wid, iters, start_evt))
            for wid in range(workers)
        ]
        reader = threading.Thread(target=_reader)
        reader.start()
        try:
            for proc in procs:
                proc.start()
            start_evt.set()
            for proc in procs:
                proc.join(timeout=180)
                assert not proc.is_alive(), "process worker hung; terminated"
                assert proc.exitcode == 0, (
                    f"process {proc.pid} exitcode={proc.exitcode}"
                )
        finally:
            for proc in procs:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=10)
            stop_reader.set()
            reader.join(timeout=10)

    assert invalid_reads == [], f"partial/mixed reads: {invalid_reads[:5]!r}"
    final_raw = target.read_bytes()
    _parse_target(kind, final_raw)  # must be one complete winner
    leftovers = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], f"leaked temps: {leftovers!r}"
    # No fixed-sibling temps from the old protocol.
    assert not (target.parent / f"{target.name}.tmp").exists()
    _sdd_cache.clear()
