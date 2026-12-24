"""Report typed ``sase run`` launch results."""

import sys


def emit_failed_launch_result(message: str) -> None:
    """Print and publish a typed failed ``sase run`` launch result."""
    from sase.ops.commands.run import emit_run_launch_result

    print(f"Error: {message}", file=sys.stderr)
    emit_run_launch_result(success=False, message=message)
