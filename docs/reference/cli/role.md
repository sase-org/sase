---
title: "sase role"
description: "Show the roles that agents of a project can have."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase role

Show agent roles, or ask for one before heavy work

Reference for `sase role`. Run `sase role --help` for the exact output on this checkout.

```text
usage: sase role [-h] {list,request} ...
```

Show the roles that agents of a project can have. A role sets how many capacity units an agent holds (its weight) and the limit it must fit under to start (its capacity). An agent that is about to run something heavy asks for a role with `sase role request`. With no subcommand, `sase role` defaults to `sase role list`.

Bare `sase role` defaults to `sase role list`.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand          | Summary                                                      |
| ------------------- | ------------------------------------------------------------ |
| `sase role list`    | List each role's weight and capacity, and where they are set |
| `sase role request` | Ask for a role's units for the rest of this turn             |

## `sase role list`

```text
usage: sase role list [-h] [-j] [-p PROJECT]
```

List each role's description, weight and capacity, with the file that sets each value. Capacity also shows the units it comes to on this machine. Each value comes from your config, then the project's own, then what the project inherits from its parent, then the built-in role. A value set nowhere comes from the `default` role.

Options:

| Option                            | Description                                                    | Default |
| --------------------------------- | -------------------------------------------------------------- | ------- |
| `-h`, `--help`                    | show this help message and exit                                | —       |
| `-j`, `--json`                    | Emit machine-readable JSON                                     | `false` |
| `-p PROJECT`, `--project PROJECT` | Project name or alias (default: the project of this directory) | —       |

## `sase role request`

```text
usage: sase role request [-h] ROLE REASON [-j]
```

Run this from inside an agent, right before a build, a test suite, or another long CPU-heavy command, and follow the reply.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |
| `-j`, `--json` | Print the reply as JSON         | `false` |

Arguments:

| Argument | Description                                                                                             |
| -------- | ------------------------------------------------------------------------------------------------------- |
| `role`   | Role to ask for, such as worker                                                                         |
| `reason` | What you will run and why. People see it, and it is the next turn's instruction if there is no room yet |

Related: [CLI command groups](index.md).
