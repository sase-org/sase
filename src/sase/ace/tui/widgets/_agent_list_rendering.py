"""Public façade for agent-list row rendering.

Implementation lives in sibling ``_agent_list_render_*`` modules; this
file re-exports the names that callers (and tests) historically import
from ``_agent_list_rendering``:

- ``_agent_list_render_layout`` — shared style constants and layout helpers.
- ``_agent_list_render_cache`` — LRU-backed render cache (+ key builder façade).
- ``_agent_list_render_agent_key`` — cache key for one agent row.
- ``_agent_list_render_agent_signature`` — runtime-suffix part of that key.
- ``_agent_list_render_banner_key`` — cache key for one group banner row.
- ``_agent_list_render_agent`` — agent row formatter (+ cached wrapper).
- ``_agent_list_render_agent_prefix`` — leading chrome for one agent row.
- ``_agent_list_render_agent_status`` — status parenthetical for one agent row.
- ``_agent_list_render_banner`` — group banner formatter (+ cached wrapper).
- ``_agent_list_render_attempt`` — prior-attempt row formatter.
"""

from ._agent_list_render_agent import (
    agent_option_id,
    cached_format_agent_option,
    format_agent_option,
    peek_cached_agent_option,
)
from ._agent_list_render_attempt import format_attempt_option
from ._agent_list_render_banner import (
    BannerMarkState,
    cached_format_banner_option,
    format_banner_option,
)
from ._agent_list_render_cache import (
    AgentRenderCache,
    agent_render_key,
    banner_render_key,
)
from ._agent_list_render_layout import assemble_padded_option

__all__ = [
    "AgentRenderCache",
    "BannerMarkState",
    "agent_option_id",
    "agent_render_key",
    "assemble_padded_option",
    "banner_render_key",
    "cached_format_agent_option",
    "cached_format_banner_option",
    "format_agent_option",
    "format_attempt_option",
    "format_banner_option",
    "peek_cached_agent_option",
]
