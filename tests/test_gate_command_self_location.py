"""Creation rejects gate commands that locate siblings through their own path.

Gate commands are exec'd through their hash-verified descriptor, so on Linux
``$0`` is ``/proc/self/fd/N`` and ``dirname "$0"`` is ``/proc/self/fd``. A command
that finds a sibling resource that way works on macOS (no ``/proc``) and fails
at answer time on Linux, after the reviewer already approved it. Creation is
the last point where the author can still fix the script.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.notification_gates.entrypoints import python_gate_command_script
from sase.notification_gates.models import GateError
from sase.notification_gates.paths import bundle_paths
from sase.notification_gates.service import create_gate
from tests._notification_gates_fixtures import gate_spec

_SELF_LOCATING_LINES = [
    'dirname "$0"',
    'here="$(dirname -- "$0")"',
    "here=`dirname $0`",
    'dirname "${0}"',
    'here="$(dirname "${BASH_SOURCE[0]}")"',
    'here="${0%/*}"',
    'here="${BASH_SOURCE%/*}"',
    "here=${0:h}",
]

_ACCEPTED_LINES = [
    'echo "$0" >&2',
    'basename "$0" >&2',
    'repo=/tmp/repo; dirname "$repo" >&2',
    '# here="$(dirname "$0")"',
    '    # dirname "$0" would name /proc/self/fd on Linux',
]


def _script(line: str) -> str:
    """Return a command whose fourth line is *line*."""
    return (
        "#!/bin/bash\n"
        "set -eu\n"
        "# Read the sibling body resource.\n"
        f"{line}\n"
        'printf \'{"status":"ok"}\\n\'\n'
    )


def _assert_rejected(exc: GateError, request_id: str) -> None:
    message = str(exc)
    assert exc.code == "invalid_command"
    assert exc.target == "commands/accept"
    assert "line 4" in message
    assert "commands/<name>" in message
    assert "/proc/self/fd/N" in message
    assert not bundle_paths("hitl", request_id).root.exists()


@pytest.mark.parametrize("line", _SELF_LOCATING_LINES)
def test_content_command_that_locates_itself_through_dollar_zero_is_rejected(
    gate_home: Path, line: str
) -> None:
    del gate_home
    request_id = "self-locating"

    with pytest.raises(GateError) as exc_info:
        create_gate(gate_spec(request_id=request_id, command=_script(line)))

    _assert_rejected(exc_info.value, request_id)


def test_source_command_that_locates_itself_through_dollar_zero_is_rejected(
    gate_home: Path,
) -> None:
    source = gate_home / "on_host"
    source.write_text(_script('body="$(dirname "$0")/register_body"'), encoding="utf-8")
    request_id = "self-locating-source"
    spec = gate_spec(request_id=request_id)
    resources = spec["resources"]
    assert isinstance(resources, list)
    resources[0].pop("content")  # type: ignore[union-attr]
    resources[0]["source"] = str(source)  # type: ignore[index]

    with pytest.raises(GateError) as exc_info:
        create_gate(spec)

    _assert_rejected(exc_info.value, request_id)


@pytest.mark.parametrize("line", _ACCEPTED_LINES)
def test_command_that_only_mentions_dollar_zero_is_created(
    gate_home: Path, line: str
) -> None:
    del gate_home

    created = create_gate(gate_spec(request_id="mentions", command=_script(line)))

    assert (created.bundle_path / "commands" / "accept").is_file()


def test_non_executable_and_elf_resources_are_not_scanned(gate_home: Path) -> None:
    """Only ``#!`` command resources are exec'd through their descriptor.

    A non-executable script run as ``sh commands/inner`` sees a real ``$0``,
    and native executables carry no shell text to scan.
    """
    spec = gate_spec(request_id="unscanned")
    resources = spec["resources"]
    assert isinstance(resources, list)
    resources.append(
        {
            "path": "commands/inner",
            "role": "command",
            "executable": False,
            "content": _script('here="$(dirname "$0")"'),
        }
    )
    elf_source = gate_home / "elf-bin"
    elf_source.write_bytes(b'\x7fELF\x00dirname "$0"\n' + b"\x00" * 64)
    resources[0].pop("content")  # type: ignore[union-attr]
    resources[0]["source"] = str(elf_source)  # type: ignore[index]

    created = create_gate(spec)

    assert (created.bundle_path / "commands" / "accept").is_file()
    assert (created.bundle_path / "commands" / "inner").is_file()


def test_python_trampoline_that_reexecs_dollar_zero_is_created(
    gate_home: Path,
) -> None:
    """The built-in ``exec python3 "$0" "$@"`` header is not a self-location."""
    del gate_home
    script = python_gate_command_script(
        "import json\nprint(json.dumps({'status': 'ok'}))\n"
    )

    created = create_gate(gate_spec(request_id="trampoline", command=script))

    assert (created.bundle_path / "commands" / "accept").read_text(
        encoding="utf-8"
    ) == script
