"""Files-deck behavior for ``DeckPanel``.

This module preserves the public import path while keeping implementation
concerns in focused private modules.
"""

from __future__ import annotations

from ._panel_files_messages import PanelFilesMessagesMixin
from ._panel_files_probe import PanelFilesProbeMixin
from ._panel_files_transition import PanelFilesTransitionMixin


class DeckPanelFilesMixin(
    PanelFilesProbeMixin,
    PanelFilesTransitionMixin,
    PanelFilesMessagesMixin,
):
    """Files rendering, probes, and message handlers for a deck panel."""


__all__ = ["DeckPanelFilesMixin"]
