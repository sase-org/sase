"""Rendering helpers for the Config Center Updates tab.

Facade preserving the original module's public import path. Implementation
lives in:

- :mod:`sase.ace.tui.modals._plugins_browser_rendering_options` — option-list
  rebuild, group banners, and row visuals.
- :mod:`sase.ace.tui.modals._plugins_browser_rendering_detail` — detail
  panel, highlight, and mark helpers.
"""

from __future__ import annotations

from ._plugins_browser_rendering_detail import PluginsBrowserRenderingDetailMixin
from ._plugins_browser_rendering_options import PluginsBrowserRenderingOptionsMixin


class PluginsBrowserRenderingMixin(
    PluginsBrowserRenderingOptionsMixin,
    PluginsBrowserRenderingDetailMixin,
):
    """Rendering and selection helpers for :class:`PluginsBrowserPane`."""


__all__ = ["PluginsBrowserRenderingMixin"]
