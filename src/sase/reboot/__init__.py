"""Bring this machine's agents back after it restarts.

:class:`sase.reboot.store.RebootStore` remembers which boots this machine had,
which of them still need a recovery, and how far that recovery got.
:func:`sase.reboot.scan.scan_for_cut_off_agents` finds the agents that a boot cut
off and decides about each. :mod:`sase.reboot.replay` starts those that come back
by themselves, and :mod:`sase.reboot.launch` keeps each of them to one process.
The rules about restarts live in the core, behind
:mod:`sase.core.machine_restart_facade`.
"""
