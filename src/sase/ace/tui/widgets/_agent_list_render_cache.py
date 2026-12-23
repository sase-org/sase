"""LRU caches for agent-list row rendering.

The caches live on the AgentList widget instance (one per widget). The key
builders capture every input that affects the rendered Option so that a cache
hit only happens when the visible output would be byte-identical to the prior
render; they live in sibling modules and are re-exported here:

- ``_agent_list_render_agent_key`` — agent row key.
- ``_agent_list_render_banner_key`` — group banner row key.
"""

from collections import OrderedDict
from typing import Any

from rich.text import Text
from textual.widgets.option_list import Option

from ._agent_list_render_agent_key import agent_file_change_hint, agent_render_key
from ._agent_list_render_banner_key import BannerMarkState, banner_render_key

__all__ = [
    "AgentRenderCache",
    "BannerMarkState",
    "agent_file_change_hint",
    "agent_render_key",
    "banner_render_key",
]

_AGENT_CACHE_MAX = 512
_BANNER_CACHE_MAX = 128


def _bounded_lru_get(cache: "OrderedDict[Any, Any]", key: Any) -> Any:
    """Move *key* to most-recent if present and return its value, else ``None``.

    LRU eviction happens in :func:`_bounded_lru_put`; ``get`` only touches
    ordering when the key already exists.
    """
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def _bounded_lru_put(
    cache: "OrderedDict[Any, Any]", key: Any, value: Any, *, maxsize: int
) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > maxsize:
        cache.popitem(last=False)


class AgentRenderCache:
    """Per-widget LRU cache for agent and banner row rendering.

    Lives on the AgentList instance so each widget owns its own bounded
    cache (separate widgets render independently and a process-wide
    cache would let an idle panel pin entries for an active one).
    """

    def __init__(self) -> None:
        self._agent: OrderedDict[tuple[Any, ...], tuple[Text, Text, str]] = (
            OrderedDict()
        )
        self._banner: OrderedDict[tuple[Any, ...], Option] = OrderedDict()

    def get_agent(self, key: tuple[Any, ...]) -> tuple[Text, Text, str] | None:
        return _bounded_lru_get(self._agent, key)

    def put_agent(self, key: tuple[Any, ...], value: tuple[Text, Text, str]) -> None:
        _bounded_lru_put(self._agent, key, value, maxsize=_AGENT_CACHE_MAX)

    def get_banner(self, key: tuple[Any, ...]) -> Option | None:
        return _bounded_lru_get(self._banner, key)

    def put_banner(self, key: tuple[Any, ...], value: Option) -> None:
        _bounded_lru_put(self._banner, key, value, maxsize=_BANNER_CACHE_MAX)

    def invalidate_agent(self, identity: Any) -> None:
        """Drop every cached entry whose key starts with *identity*.

        Used by ``patch_agent_row`` callers to bust stale renders without
        flushing the whole cache. Keys are tuples whose first element is
        ``agent.identity`` (see :func:`agent_render_key`).
        """
        stale = [k for k in self._agent if k and k[0] == identity]
        for k in stale:
            self._agent.pop(k, None)

    def clear(self) -> None:
        self._agent.clear()
        self._banner.clear()

    def __len__(self) -> int:
        return len(self._agent) + len(self._banner)
