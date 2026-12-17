"""SAVEALL regressions for Textual Strip self-cycle guards."""

from __future__ import annotations

import inspect
from collections import Counter

import pytest
from rich.segment import Segment
from textual.cache import LRUCache
from textual.strip import Strip

from sase.ace.tui.util import textual_cycle_guards as guards
from tests.ace.tui._gc_cycles import collect_cyclic_garbage

_STRIP = "textual.strip.Strip"
_FIFO = "textual.cache.FIFOCache"
_LIST = "builtins.list"
_SEGMENT = "rich.segment.Segment"


def _wanted(counts: Counter[str]) -> dict[str, int]:
    return {name: int(counts.get(name, 0)) for name in (_STRIP, _FIFO, _LIST, _SEGMENT)}


def _drop_full_width_divide() -> None:
    strip = Strip([Segment("hello world")], 11)
    strip.divide([11])
    del strip


def _drop_full_width_crop_extend() -> None:
    strip = Strip([Segment("hello world")], 11)
    strip.crop_extend(0, 11, None)
    del strip


def test_install_is_idempotent_and_keeps_divide_signature() -> None:
    original_signature = inspect.signature(guards._UNPATCHED_DIVIDE)
    guards.install_textual_cycle_guards()
    guards.install_textual_cycle_guards()
    assert inspect.signature(Strip.divide) == original_signature
    assert inspect.signature(Strip.crop_extend) == inspect.signature(
        guards._UNPATCHED_CROP_EXTEND
    )


def test_divide_full_width_returns_fresh_self_list_and_does_not_cache() -> None:
    guards.install_textual_cycle_guards()
    strip = Strip([Segment("hello")], 5)
    first = strip.divide([5])
    second = strip.divide([5])
    assert list(first) == [strip]
    assert first[0] is strip
    assert list(second) == [strip]
    assert first is not second
    cache = getattr(strip, "_divide_cache", None)
    if cache is not None:
        assert cache.get((5,)) is None


def test_divide_other_cuts_still_delegate() -> None:
    guards.install_textual_cycle_guards()
    strip = Strip([Segment("hello world")], 11)
    parts = strip.divide([5, 11])
    assert len(parts) == 2
    assert parts[0] is not strip
    assert parts[0].cell_length == 5
    assert parts[1].cell_length == 6
    cache = getattr(strip, "_divide_cache", None)
    if cache is not None:
        cached = cache.get((5, 11))
        assert cached is not None
        assert list(cached) == list(parts)


def test_divide_full_width_leaves_no_cyclic_garbage() -> None:
    guards.install_textual_cycle_guards()
    observed = _wanted(collect_cyclic_garbage(_drop_full_width_divide, repeat=3))
    assert observed[_STRIP] == 0
    assert observed[_FIFO] == 0
    assert observed[_LIST] == 0
    assert observed[_SEGMENT] == 0


def test_crop_extend_full_width_leaves_no_cyclic_garbage() -> None:
    guards.install_textual_cycle_guards()
    strip = Strip([Segment("hello")], 5)
    result = strip.crop_extend(0, 5, None)
    assert result is strip
    cache = getattr(strip, "_crop_extend_cache", None)
    if cache is not None:
        assert cache.get((0, 5, None)) is None
    observed = _wanted(collect_cyclic_garbage(_drop_full_width_crop_extend, repeat=3))
    assert observed[_STRIP] == 0
    assert observed[_FIFO] == 0
    assert observed[_SEGMENT] == 0


def test_guard_is_noop_when_probe_finds_no_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guards, "_probe_strip_divide_self_cycle", lambda: False)
    monkeypatch.setattr(guards, "_probe_strip_crop_extend_self_cycle", lambda: False)
    monkeypatch.setattr(guards, "_DIVIDE_DECIDED", False)
    monkeypatch.setattr(guards, "_CROP_EXTEND_DECIDED", False)
    monkeypatch.setattr(Strip, "divide", guards._UNPATCHED_DIVIDE)
    monkeypatch.setattr(Strip, "crop_extend", guards._UNPATCHED_CROP_EXTEND)

    guards.install_textual_cycle_guards()

    assert Strip.divide is guards._UNPATCHED_DIVIDE
    assert Strip.crop_extend is guards._UNPATCHED_CROP_EXTEND


def test_unpatched_divide_still_creates_the_self_cycle() -> None:
    """The Textual bug remains on the captured original; the guard is needed."""

    def drop_unpatched() -> None:
        strip = Strip([Segment("hello world")], 11)
        guards._UNPATCHED_DIVIDE(strip, [11])
        del strip

    observed = _wanted(collect_cyclic_garbage(drop_unpatched, repeat=3))
    assert observed[_STRIP] >= 1
    assert observed[_FIFO] >= 1
    assert observed[_LIST] >= 1


def test_crop_extend_negative_start_full_width_leaves_no_cyclic_garbage() -> None:
    """Negative-start full-width crops clamp to 0 and must not cache self."""
    guards.install_textual_cycle_guards()
    strip = Strip([Segment("hello")], 5)
    result = strip.crop_extend(-2, 5, None)
    assert result is strip
    cache = getattr(strip, "_crop_extend_cache", None)
    if cache is not None:
        assert cache.get((-2, 5, None)) is None

    def drop_guarded() -> None:
        item = Strip([Segment("hello world")], 11)
        item.crop_extend(-2, 11, None)
        del item

    def drop_unpatched() -> None:
        item = Strip([Segment("hello world")], 11)
        guards._UNPATCHED_CROP_EXTEND(item, -2, 11, None)
        del item

    guarded = _wanted(collect_cyclic_garbage(drop_guarded, repeat=3))
    assert guarded[_STRIP] == 0
    assert guarded[_FIFO] == 0
    assert guarded[_SEGMENT] == 0

    unpatched = _wanted(collect_cyclic_garbage(drop_unpatched, repeat=3))
    assert unpatched[_STRIP] >= 1
    assert unpatched[_FIFO] >= 1


def test_install_reapplies_guards_when_unpatched_after_decided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-calling install repairs unpatched Strip methods even once decided."""
    guards.install_textual_cycle_guards()
    assert Strip.divide is guards._divide_without_owner_cache
    assert Strip.crop_extend is guards._crop_extend_without_owner_cache

    monkeypatch.setattr(Strip, "divide", guards._UNPATCHED_DIVIDE)
    monkeypatch.setattr(Strip, "crop_extend", guards._UNPATCHED_CROP_EXTEND)
    assert guards._DIVIDE_DECIDED is True
    assert guards._CROP_EXTEND_DECIDED is True

    guards.install_textual_cycle_guards()

    assert Strip.divide is guards._divide_without_owner_cache
    assert Strip.crop_extend is guards._crop_extend_without_owner_cache


def test_lru_cache_clear_leaves_no_cyclic_garbage() -> None:
    """Clearing a populated Textual ``LRUCache`` must break its ring links."""
    guards.install_textual_cycle_guards()
    cache: LRUCache[int, Strip] = LRUCache(16)

    def clear_populated() -> None:
        for i in range(4):
            cache[i] = Strip([Segment(f"row-{i}")], 5)
        cache.clear()

    observed = _wanted(collect_cyclic_garbage(clear_populated, repeat=3))
    assert observed[_STRIP] == 0
    assert observed[_FIFO] == 0
    assert observed[_LIST] == 0
    assert observed[_SEGMENT] == 0

    def clear_unpatched() -> None:
        for i in range(4):
            cache[i] = Strip([Segment(f"row-{i}")], 5)
        guards._UNPATCHED_LRU_CLEAR(cache)

    unpatched = _wanted(collect_cyclic_garbage(clear_unpatched, repeat=3))
    assert unpatched[_STRIP] >= 4
    assert unpatched[_LIST] >= 4


def test_lru_cache_discard_single_entry_leaves_no_cyclic_garbage() -> None:
    """Discarding the sole entry of ``LRUCache`` must not strand a 1-node cycle."""
    guards.install_textual_cycle_guards()
    cache: LRUCache[int, Strip] = LRUCache(16)

    def discard_sole_entry() -> None:
        cache[1] = Strip([Segment("only")], 4)
        cache.discard(1)

    observed = _wanted(collect_cyclic_garbage(discard_sole_entry, repeat=3))
    assert observed[_STRIP] == 0
    assert observed[_FIFO] == 0
    assert observed[_LIST] == 0
    assert observed[_SEGMENT] == 0

    def discard_unpatched() -> None:
        cache[1] = Strip([Segment("only")], 4)
        guards._UNPATCHED_LRU_DISCARD(cache, 1)

    unpatched = _wanted(collect_cyclic_garbage(discard_unpatched, repeat=3))
    assert unpatched[_STRIP] >= 1
    assert unpatched[_LIST] >= 1


def test_lru_cache_guards_reapply_and_honor_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LRU cache guards honor negative probes and repair external unpatching."""
    guards.install_textual_cycle_guards()
    assert LRUCache.clear is guards._lru_clear_without_cycle
    assert LRUCache.discard is guards._lru_discard_without_cycle

    monkeypatch.setattr(LRUCache, "clear", guards._UNPATCHED_LRU_CLEAR)
    monkeypatch.setattr(LRUCache, "discard", guards._UNPATCHED_LRU_DISCARD)
    guards.install_textual_cycle_guards()
    assert LRUCache.clear is guards._lru_clear_without_cycle
    assert LRUCache.discard is guards._lru_discard_without_cycle

    monkeypatch.setattr(guards, "_probe_lru_cache_clear_cycle", lambda: False)
    monkeypatch.setattr(guards, "_probe_lru_cache_discard_cycle", lambda: False)
    monkeypatch.setattr(guards, "_LRU_CLEAR_DECIDED", False)
    monkeypatch.setattr(guards, "_LRU_DISCARD_DECIDED", False)
    monkeypatch.setattr(LRUCache, "clear", guards._UNPATCHED_LRU_CLEAR)
    monkeypatch.setattr(LRUCache, "discard", guards._UNPATCHED_LRU_DISCARD)
    guards.install_textual_cycle_guards()
    assert LRUCache.clear is guards._UNPATCHED_LRU_CLEAR
    assert LRUCache.discard is guards._UNPATCHED_LRU_DISCARD
