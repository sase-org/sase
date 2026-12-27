"""Bring this machine's agents back after it restarts.

:class:`sase.reboot.store.RebootStore` remembers which boots this machine had,
which of them still need a recovery, and how far that recovery got. The rules
about restarts live in the core, behind :mod:`sase.core.machine_restart_facade`.
"""
