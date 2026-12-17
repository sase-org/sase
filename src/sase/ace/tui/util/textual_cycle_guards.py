"""Feature-probed workarounds for Textual caches that retain cyclic garbage.

Textual ``Strip.divide`` caches ``[self]`` when the only cut is the strip's
own cell length, and ``Strip.crop_extend`` caches ``self`` when the crop is
the full width. Each creates a cycle (Strip → FIFOCache → dict → … → Strip)
that only a generational collection can free.

Textual ``LRUCache.clear`` also drops ``self._head = []`` without breaking the
circular doubly-linked ``[PREV, NEXT, KEY, VALUE]`` ring (used by
``OptionList._option_render_cache`` and other Textual caches), and
``LRUCache.discard`` on a single-item cache leaves the removed ``[link, link,
key, value]`` node pointing to itself. Each leaves orphaned circular rings of
cached ``Strip`` instances in cyclic garbage on full-panel repaints.

Guards are feature-probed against the unpatched methods: if Textual has
fixed a cycle, or the private cache attribute is gone, install is a no-op.
Wrappers are idempotent and keep the original signature and return type.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import wraps
from typing import Any

from rich.segment import Segment
from rich.style import Style
from textual.cache import LRUCache
from textual.strip import Strip

log = logging.getLogger(__name__)

_UNPATCHED_DIVIDE = Strip.divide
_UNPATCHED_CROP_EXTEND = Strip.crop_extend
_UNPATCHED_LRU_CLEAR = LRUCache.clear
_UNPATCHED_LRU_DISCARD = LRUCache.discard
_DIVIDE_DECIDED = False
_CROP_EXTEND_DECIDED = False
_LRU_CLEAR_DECIDED = False
_LRU_DISCARD_DECIDED = False

__all__ = ["install_textual_cycle_guards"]


class _ProbeSentinel:
    __slots__ = ("__weakref__",)


def _break_lru_ring(head: object) -> None:
    """Clear every circular doubly-linked ``LRUCache`` node reachable from *head*."""
    if not isinstance(head, list):
        return
    cur: object = head
    while isinstance(cur, list) and len(cur) >= 2:
        nxt = cur[1]
        cur.clear()
        cur = nxt


def _cache_holds_owner(cache: Any, owner: object, key: object) -> bool:
    """Return True when *cache* stores *owner* (or a list containing it)."""
    if cache is None:
        return False
    getter = getattr(cache, "get", None)
    if getter is None:
        return False
    try:
        cached = getter(key)
    except Exception:
        return False
    if cached is owner:
        return True
    if isinstance(cached, list):
        return any(item is owner for item in cached)
    return False


def _probe_strip_divide_self_cycle() -> bool:
    """Return True when unpatched ``Strip.divide`` caches ``[self]``."""
    if not hasattr(Strip, "divide"):
        return False
    strip = Strip([Segment("probe")], 5)
    cache = getattr(strip, "_divide_cache", None)
    if cache is None:
        return False
    try:
        _UNPATCHED_DIVIDE(strip, [strip.cell_length])
        return _cache_holds_owner(cache, strip, (strip.cell_length,))
    except Exception:
        return False
    finally:
        try:
            cache.clear()
        except Exception:
            pass


def _probe_strip_crop_extend_self_cycle() -> bool:
    """Return True when unpatched ``Strip.crop_extend`` caches ``self``."""
    if not hasattr(Strip, "crop_extend"):
        return False
    strip = Strip([Segment("probe")], 5)
    cache = getattr(strip, "_crop_extend_cache", None)
    if cache is None:
        return False
    cell_length = strip.cell_length
    try:
        for start in (0, -1):
            _UNPATCHED_CROP_EXTEND(strip, start, cell_length, None)
            if _cache_holds_owner(cache, strip, (start, cell_length, None)):
                return True
        return False
    except Exception:
        return False
    finally:
        try:
            cache.clear()
        except Exception:
            pass


def _probe_lru_ring_retained(
    action: Callable[[LRUCache[int, _ProbeSentinel]], None],
    *,
    item_count: int,
) -> bool:
    """Return True when *action* leaves a populated ring node retaining its sentinel."""
    if not hasattr(LRUCache, "clear") or not hasattr(LRUCache, "discard"):
        return False
    sentinel = _ProbeSentinel()
    ref = weakref.ref(sentinel)
    cache: LRUCache[int, _ProbeSentinel] = LRUCache(4)
    cache[1] = sentinel
    for key in range(2, item_count + 1):
        cache[key] = _ProbeSentinel()
    del sentinel
    head = getattr(cache, "_head", None)
    if not isinstance(head, list):
        return False
    try:
        action(cache)
        return bool(head) and ref() is not None
    except Exception:
        return False
    finally:
        _break_lru_ring(head)


def _probe_lru_cache_clear_cycle() -> bool:
    """Return True when unpatched ``LRUCache.clear`` orphans its node ring."""
    return _probe_lru_ring_retained(_UNPATCHED_LRU_CLEAR, item_count=2)


def _probe_lru_cache_discard_cycle() -> bool:
    """Return True when unpatched ``LRUCache.discard`` leaves a 1-node cycle."""
    return _probe_lru_ring_retained(
        lambda cache: _UNPATCHED_LRU_DISCARD(cache, 1),
        item_count=1,
    )


@wraps(_UNPATCHED_DIVIDE)
def _divide_without_owner_cache(self: Strip, cuts: Iterable[int]) -> Sequence[Strip]:
    """Return a fresh ``[self]`` for a full-width cut; otherwise delegate."""
    cuts_list = list(cuts)
    cell_length = self.cell_length
    filtered = [cut for cut in cuts_list if cut <= cell_length]
    if filtered == [cell_length]:
        return [self]
    return _UNPATCHED_DIVIDE(self, cuts_list)


@wraps(_UNPATCHED_CROP_EXTEND)
def _crop_extend_without_owner_cache(
    self: Strip, start: int, end: int, style: Style | None
) -> Strip:
    """Return ``self`` for a full-width crop without caching it."""
    if start <= 0 and end == self.cell_length:
        return self
    return _UNPATCHED_CROP_EXTEND(self, start, end, style)


@wraps(_UNPATCHED_LRU_CLEAR)
def _lru_clear_without_cycle(self: LRUCache[Any, Any]) -> None:
    """Clear *self* and unlink every node in its orphaned circular ring."""
    head = getattr(self, "_head", None)
    _UNPATCHED_LRU_CLEAR(self)
    _break_lru_ring(head)


@wraps(_UNPATCHED_LRU_DISCARD)
def _lru_discard_without_cycle(self: LRUCache[Any, Any], key: Any) -> None:
    """Discard *key* and clear the unlinked node so a 1-item cache cannot self-cycle."""
    cache_dict = getattr(self, "_cache", None)
    link = cache_dict.get(key) if isinstance(cache_dict, dict) else None
    _UNPATCHED_LRU_DISCARD(self, key)
    if isinstance(link, list):
        link.clear()


_divide_without_owner_cache._sase_cycle_guard = True  # type: ignore[attr-defined]
_crop_extend_without_owner_cache._sase_cycle_guard = True  # type: ignore[attr-defined]
_lru_clear_without_cycle._sase_cycle_guard = True  # type: ignore[attr-defined]
_lru_discard_without_cycle._sase_cycle_guard = True  # type: ignore[attr-defined]

_DEFAULT_PROBE_DIVIDE = _probe_strip_divide_self_cycle
_DEFAULT_PROBE_CROP_EXTEND = _probe_strip_crop_extend_self_cycle
_DEFAULT_PROBE_LRU_CLEAR = _probe_lru_cache_clear_cycle
_DEFAULT_PROBE_LRU_DISCARD = _probe_lru_cache_discard_cycle
_NOOP_DIVIDE: object | None = None
_NOOP_CROP_EXTEND: object | None = None
_NOOP_LRU_CLEAR: object | None = None
_NOOP_LRU_DISCARD: object | None = None


@dataclass(frozen=True)
class _GuardSpec:
    target: type[Any]
    method_name: str
    wrapper: object
    decided_attr: str
    noop_attr: str
    probe_attr: str
    default_probe: Callable[[], bool]


_GUARD_SPECS: tuple[_GuardSpec, ...] = (
    _GuardSpec(
        Strip,
        "divide",
        _divide_without_owner_cache,
        "_DIVIDE_DECIDED",
        "_NOOP_DIVIDE",
        "_probe_strip_divide_self_cycle",
        _DEFAULT_PROBE_DIVIDE,
    ),
    _GuardSpec(
        Strip,
        "crop_extend",
        _crop_extend_without_owner_cache,
        "_CROP_EXTEND_DECIDED",
        "_NOOP_CROP_EXTEND",
        "_probe_strip_crop_extend_self_cycle",
        _DEFAULT_PROBE_CROP_EXTEND,
    ),
    _GuardSpec(
        LRUCache,
        "clear",
        _lru_clear_without_cycle,
        "_LRU_CLEAR_DECIDED",
        "_NOOP_LRU_CLEAR",
        "_probe_lru_cache_clear_cycle",
        _DEFAULT_PROBE_LRU_CLEAR,
    ),
    _GuardSpec(
        LRUCache,
        "discard",
        _lru_discard_without_cycle,
        "_LRU_DISCARD_DECIDED",
        "_NOOP_LRU_DISCARD",
        "_probe_lru_cache_discard_cycle",
        _DEFAULT_PROBE_LRU_DISCARD,
    ),
)


def _already_guarded(current: object, wrapper: object) -> bool:
    return current is wrapper or bool(getattr(current, "_sase_cycle_guard", False))


def _install_guard(spec: _GuardSpec) -> None:
    """Install one probed guard and re-install if externally unpatched."""
    module_globals = globals()
    current = getattr(spec.target, spec.method_name)
    decided = bool(module_globals[spec.decided_attr])
    noop_target = module_globals[spec.noop_attr]
    if decided and (_already_guarded(current, spec.wrapper) or current is noop_target):
        return
    if not _already_guarded(current, spec.wrapper):
        probe_fn: Callable[[], bool] = module_globals[spec.probe_attr]
        if probe_fn():
            setattr(spec.target, spec.method_name, spec.wrapper)
        elif probe_fn is spec.default_probe:
            module_globals[spec.noop_attr] = current
    module_globals[spec.decided_attr] = True


def install_textual_cycle_guards() -> None:
    """Install feature-probed Textual cache and Strip cycle guards.

    Safe to call repeatedly: skips probing once decided unless an active guarded
    method was unpatched externally. Never raises: a probe or patch failure
    leaves Textual methods unchanged so TUI import cannot fail because of this.
    """
    try:
        for spec in _GUARD_SPECS:
            _install_guard(spec)
    except Exception:
        log.exception("textual cycle guards failed to install")
