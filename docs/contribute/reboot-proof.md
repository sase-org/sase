---
title: Prove reboot recovery
description: Restart disposable virtual machines and check what SASE brings back.
---

# Prove reboot recovery

The tests of [reboot recovery](../reference/automation/reboot-recovery.md) simulate a
restart. `tools/reboot_vm_proof` performs real ones, in disposable QEMU machines with
systemd, a SASE service that starts at boot, and a scripted model that needs no account.
Run it by hand after a change to recovery, the service host, or `sase reboot`:

```bash
.venv/bin/python tools/reboot_vm_proof                  # every run, side by side
.venv/bin/python tools/reboot_vm_proof -r planned -k    # one run, and keep its disk
```

| Run         | How the machine goes down                                                            |
| ----------- | ------------------------------------------------------------------------------------ |
| `planned`   | `sase reboot`, with a password for `sudo` and a commit that has to finish first      |
| `plain`     | `reboot`, then `sase reboot resume --all`, then another `reboot` within ten minutes  |
| `power-cut` | QEMU is killed, then `sase reboot resume --all`                                      |
| `password`  | It stays up: someone cancels, ignores, or fails the password prompt of `sase reboot` |
| `tui`       | It stays up: someone reboots from the TUI and calls it off after the password        |

Before the first three, there is an agent in every state that recovery tells apart, and
an epic with one working phase. A bead is canceled and three hours pass while the
machine is off. The tool compares workspaces, processes, commits, and the turns that the
model was asked for with what SASE promises. It prints one row for each promise and
exits with `1` if any was broken. `results.json` in the printed directory has the
details.

It needs `qemu-system-x86_64`, `genisoimage`, and about 6 GB of memory for each run.
Without access to `/dev/kvm` the processor is emulated, which is about ten times slower,
and a watched command gets more time to start. The first run downloads a Debian image
and keeps it in `~/.cache/sase-reboot-vm`. The machines under test have no network. No
`just` recipe or CI job runs this tool, and the part that launches agents refuses to
start outside its own machine.
