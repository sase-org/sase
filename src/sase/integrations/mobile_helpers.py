"""Hidden mobile helper bridge operations."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, TextIO

from ._mobile_helper_beads import (
    beads_list_response,
    beads_show_response,
)
from ._mobile_helper_catalog import (
    macro_catalog_response,
    patch_tags_response,
)
from ._mobile_helper_common import (
    GATEWAY_WIRE_SCHEMA_VERSION,
    MobileHelperBridgeError as _MobileHelperBridgeError,
    MobileHelperNotFoundError as _MobileHelperNotFoundError,
    MobileUpdateAlreadyRunning as _MobileUpdateAlreadyRunning,
    MobileUpdateJobNotFound as _MobileUpdateJobNotFound,
    read_request as _read_request,
)
from ._mobile_helper_updates import (
    update_start_response,
    update_status_response,
)

__all__ = [
    "GATEWAY_WIRE_SCHEMA_VERSION",
    "handle_mobile_helper_bridge",
]


def handle_mobile_helper_bridge(
    args: argparse.Namespace,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    """Run one fixed mobile helper bridge operation over JSON stdin/stdout."""
    try:
        request = _read_request(stdin)
        operation = getattr(args, "mobile_helper_bridge_subcommand", None)
        if operation == "changespec-tags":
            response = patch_tags_response(request)
        elif operation in {"macro-catalog", "xprompt-catalog"}:
            # The retired catalog spelling is always accepted as an alias
            # of `macro-catalog`.
            response = macro_catalog_response(request)
        elif operation == "beads-list":
            response = beads_list_response(request)
        elif operation == "beads-show":
            response = beads_show_response(request)
        elif operation == "update-start":
            response = update_start_response(request)
        elif operation == "update-status":
            response = update_status_response(request)
        else:
            raise _MobileHelperBridgeError("unknown mobile helper bridge operation")
    except (
        _MobileHelperNotFoundError,
        _MobileUpdateAlreadyRunning,
        _MobileUpdateJobNotFound,
    ) as exc:
        print(f"mobile helper bridge error: {exc}", file=stderr)
        return 4
    except (_MobileHelperBridgeError, ValueError, TypeError) as exc:
        print(f"mobile helper bridge error: {exc}", file=stderr)
        return 2

    json.dump(response, stdout, separators=(",", ":"))
    stdout.write("\n")
    return 0
