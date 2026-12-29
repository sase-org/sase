"""Direct macOS system calls for process and boot facts.

macOS has no ``/proc``, and starting ``ps`` or ``sysctl`` costs milliseconds
of CPU per check. These helpers read the same facts from the kernel in
microseconds. Every reader returns ``None`` when the direct call cannot answer
(another platform, no library, a permission error, a short record), so callers
keep their command as a fallback.
"""

from __future__ import annotations

import errno
import functools
import struct
import sys
from dataclasses import dataclass
from typing import Any

_SYSTEM_LIBRARY = "/usr/lib/libSystem.B.dylib"

# <sys/proc_info.h>: flavor and field offsets of ``struct proc_bsdinfo``.
_PROC_PIDTBSDINFO = 3
_BSDINFO_SIZE = 136
_BSDINFO_STATUS_OFFSET = 4
_BSDINFO_START_SECONDS_OFFSET = 120
# With ``arg`` 0 the kernel reports a zombie as ``ESRCH``; 1 includes zombies.
_INCLUDE_ZOMBIES = 1
# <sys/proc.h>
_SZOMB = 5

_TIMEVAL_SIZE = 16
_MAX_PID = 2**31 - 1


@dataclass(frozen=True, slots=True)
class DarwinProcess:
    """Kernel facts about one existing macOS process."""

    start_seconds: int
    is_zombie: bool


def read_darwin_process(pid: int) -> DarwinProcess | None:
    """Return the kernel's record of *pid*, or ``None`` when it is unavailable.

    Raises:
        ProcessLookupError: The kernel says that no such process exists.
    """
    library = _load_system_library()
    if library is None or not 0 <= pid <= _MAX_PID:
        return None

    import ctypes

    buffer = ctypes.create_string_buffer(_BSDINFO_SIZE)
    ctypes.set_errno(0)
    size = library.proc_pidinfo(
        pid, _PROC_PIDTBSDINFO, _INCLUDE_ZOMBIES, buffer, _BSDINFO_SIZE
    )
    if size <= 0 and ctypes.get_errno() == errno.ESRCH:
        raise ProcessLookupError(errno.ESRCH, "No such process", str(pid))
    if size != _BSDINFO_SIZE:
        return None
    (status,) = struct.unpack_from("=I", buffer, _BSDINFO_STATUS_OFFSET)
    (start_seconds,) = struct.unpack_from("=Q", buffer, _BSDINFO_START_SECONDS_OFFSET)
    return DarwinProcess(start_seconds=start_seconds, is_zombie=status == _SZOMB)


def read_darwin_boot_seconds() -> int | None:
    """Return the kernel boot time in epoch seconds, or ``None``.

    Never cache the result: macOS can shift the boot time when it corrects the
    clock, and a stale copy could make live processes look like leftovers of a
    previous boot.
    """
    library = _load_system_library()
    if library is None:
        return None

    import ctypes

    buffer = ctypes.create_string_buffer(_TIMEVAL_SIZE)
    size = ctypes.c_size_t(_TIMEVAL_SIZE)
    result = library.sysctlbyname(b"kern.boottime", buffer, ctypes.byref(size), None, 0)
    if result != 0 or size.value != _TIMEVAL_SIZE:
        return None
    (boot_seconds,) = struct.unpack_from("=q", buffer)
    return boot_seconds if boot_seconds > 0 else None


@functools.cache
def _load_system_library() -> Any | None:
    """Load the system library on first use, on macOS only."""
    if sys.platform != "darwin":
        return None

    import ctypes

    try:
        library = ctypes.CDLL(_SYSTEM_LIBRARY, use_errno=True)
        library.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        library.proc_pidinfo.restype = ctypes.c_int
        library.sysctlbyname.argtypes = [
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        library.sysctlbyname.restype = ctypes.c_int
    except (AttributeError, OSError):
        return None
    return library


__all__ = [
    "DarwinProcess",
    "read_darwin_boot_seconds",
    "read_darwin_process",
]
