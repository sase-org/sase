"""Let a turn either finish or be stopped, but never both.

Once the model is done, the host finalizes the turn and may commit its work. A
stop that comes later has to let it finish. A stop that came first has to keep
the host from beginning. So both take one short lock and leave a durable mark
under it:

- The runner calls :func:`begin_finish` before it finalizes. That records the
  finish, or raises :class:`TurnStoppedError` when the stop was first.
- A stop holds :func:`finish_boundary` while it checks the turn a last time
  (:func:`is_finishing`), records what it is about to do and sends the first
  signal.

The lock is the one that hijacks reserve their target with, so a person's
hijack is kept apart from a stop as well.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

_FILENAME = ".sase_turn_finishing.json"

#: A stop that cannot get the lock is repeated later. A runner waits longer,
#: because nobody repeats its finish.
_STOP_LOCK_SECONDS = 10.0
_FINISH_LOCK_SECONDS = 60.0

_logger = logging.getLogger(__name__)


class TurnStoppedError(Exception):
    """This turn was stopped before it could finish, so it must not commit."""


@contextmanager
def finish_boundary(timeout: float = _STOP_LOCK_SECONDS) -> Iterator[None]:
    """Keep every turn from beginning to finish, and every hijack from starting.

    Hold it only for a check and a signal, never for a snapshot or a wait. It is
    outside the workspace claim lock (see :mod:`sase.agent.hijack.locks`).
    """
    from sase.agent.hijack.ledger import target_index_lock_path
    from sase.agent.hijack.locks import acquire_hijack_lock

    with acquire_hijack_lock("target_index", target_index_lock_path(), timeout=timeout):
        yield


def begin_finish(artifacts_dir: str) -> None:
    """Record that the calling runner finishes its turn in *artifacts_dir*.

    Raises :class:`TurnStoppedError` when the turn was stopped first. The runner
    then goes on as if the signal had just arrived.

    Trouble with the lock or the record does not lose a finished turn. A stop
    needs the same lock, and has to write to the same directory, before it may
    send a signal.
    """
    with ExitStack() as held:
        try:
            held.enter_context(finish_boundary(_FINISH_LOCK_SECONDS))
        except Exception:  # noqa: BLE001 - see the docstring.
            _logger.warning("Finishing %s without the lock", artifacts_dir)
        reason = _stopped_first(artifacts_dir)
        if reason is None:
            _record_finish(artifacts_dir)
            return
    from sase.axe.runner_signals import mark_killed, was_killed

    if not was_killed():
        mark_killed()
    raise TurnStoppedError(reason)


def end_finish(artifacts_dir: str) -> None:
    """Forget the finish of an earlier step, because the model works again."""
    from sase.finalizers.owned_turn import finalizer_owned_turn_is_active

    if not finalizer_owned_turn_is_active():
        (Path(artifacts_dir) / _FILENAME).unlink(missing_ok=True)


def is_finishing(
    artifacts_dir: str | Path, pid: int | None, process_identity: str | None
) -> bool:
    """Return whether that process recorded that it finishes this turn.

    An unreadable record counts, because it may be a real one.
    """
    try:
        loaded = json.loads(
            (Path(artifacts_dir) / _FILENAME).read_text(encoding="utf-8")
        )
        return loaded["pid"] == pid and (
            process_identity is None or loaded["process_identity"] == process_identity
        )
    except FileNotFoundError:
        return False
    except (OSError, ValueError, TypeError, KeyError):
        return True


def _stopped_first(artifacts_dir: str) -> str | None:
    """Return why this turn was stopped, or ``None`` if it may finish."""
    from sase.agent._user_kill_intent import (
        has_reboot_stop,
        own_bead_cancel_intent,
        withdraw_bead_cancel_intent,
    )
    from sase.agent.bead_cancel import canceled_start
    from sase.axe.runner_signals import was_killed

    if has_reboot_stop(artifacts_dir):
        return "the turn was paused for a machine restart"
    intent = own_bead_cancel_intent(artifacts_dir)
    if intent is None:
        return None
    if was_killed() or canceled_start(artifacts_dir) is not None:
        return str(intent.get("reason") or "its bead was canceled")
    # Whoever wanted to stop this turn died before the signal went out, and the
    # bead was reopened since.
    withdraw_bead_cancel_intent(artifacts_dir)
    return None


def _record_finish(artifacts_dir: str) -> None:
    from sase.core.atomic_json import write_json_marker_atomic
    from sase.core.process_identity import process_identity_token

    pid = os.getpid()
    try:
        write_json_marker_atomic(
            Path(artifacts_dir) / _FILENAME,
            {
                "schema_version": 1,
                "pid": pid,
                "process_identity": process_identity_token(pid) or None,
            },
        )
    except OSError:  # See begin_finish.
        _logger.warning(
            "Could not record that %s is finishing", artifacts_dir, exc_info=True
        )


__all__ = [
    "TurnStoppedError",
    "begin_finish",
    "end_finish",
    "finish_boundary",
    "is_finishing",
]
