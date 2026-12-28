---
title: "sase reboot"
description: "Inspect recovery after this machine restarted."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase reboot

Inspect this machine's last restart and resume paused agents

Reference for `sase reboot`. Run `sase reboot --help` for the exact output on this checkout.

```text
usage: sase reboot [-h] {resume,status} ...
```

Inspect recovery after this machine restarted. Running sase reboot by itself only prints this help.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand           | Summary                                                   |
| -------------------- | --------------------------------------------------------- |
| `sase reboot resume` | Continue one paused agent or all eligible agents in place |
| `sase reboot status` | Show the latest restart and outstanding pauses            |

## `sase reboot resume`

```text
usage: sase reboot resume [-h] ([NAME] | -a)
```

Request a new turn in each paused agent's existing workspace. Check sase reboot status for unsaved work and interrupted commits first. Recovery retries deferred requests when the machine is ready.

Options:

| Option         | Description                             | Default |
| -------------- | --------------------------------------- | ------- |
| `-a`, `--all`  | Request each eligible reboot pause once | `false` |
| `-h`, `--help` | show this help message and exit         | —       |

Arguments:

| Argument | Description                              |
| -------- | ---------------------------------------- |
| `name`   | Exact local name from sase reboot status |

## `sase reboot status`

```text
usage: sase reboot status [-h] [-j]
```

Read the last recorded restart, including settled and carried pauses, without starting agents or changing recovery state.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |
| `-j`, `--json` | Print machine-readable JSON     | `false` |

Related: [CLI command groups](index.md).
