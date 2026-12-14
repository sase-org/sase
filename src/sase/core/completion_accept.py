"""How accepting a completion row treats what the prompt already picks.

``sase_core`` plans every project and model accept. These names are its wire
values (``CompletionAcceptModeWire`` and ``CompletionAcceptStatusWire``).
"""

from __future__ import annotations

from typing import Literal

CompletionAcceptMode = Literal["replace", "add"]
"""``replace`` makes the row the only project or model; ``add`` keeps the others."""

CompletionAcceptStatus = Literal["applied", "already_present", "refused"]
"""``already_present`` only drops the typed query; ``refused`` changes nothing."""

__all__ = ["CompletionAcceptMode", "CompletionAcceptStatus"]
