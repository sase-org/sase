"""Antigravity (`agy`) LLM provider public import facade.

The implementation lives in focused siblings:

- ``_agy_provider`` -- :class:`AgyProvider` and its plugin hooks
- ``_agy_invocation`` -- print-mode invoke loop and no-progress recovery
- ``_agy_subprocess`` -- one ``agy --print`` cycle
- ``_agy_cli`` -- executable discovery and print-mode directive
"""

from ._agy_cli import AGY_PRINT_MODE_DIRECTIVE
from ._agy_provider import AgyProvider

__all__ = ["AGY_PRINT_MODE_DIRECTIVE", "AgyProvider"]
