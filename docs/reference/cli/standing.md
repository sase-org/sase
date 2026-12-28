---
title: "sase standing"
description: "A standing task names a statement a scheduled job checks."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase standing

Inspect and manage standing tasks across enabled projects

Reference for `sase standing`. Run `sase standing --help` for the exact output on this checkout.

```text
usage: sase standing [-h] {list,new,pause,resume} ...
```

A standing task names a statement a scheduled job checks. With no subcommand, `sase standing` defaults to `sase standing list`. Only a person can create, pause or resume a task.

Bare `sase standing` defaults to `sase standing list`.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand             | Summary                                                    |
| ---------------------- | ---------------------------------------------------------- |
| `sase standing list`   | Show standing tasks, missing tasks and local check results |
| `sase standing new`    | Create or reopen a configured job's standing task          |
| `sase standing pause`  | Pause new runs and record why                              |
| `sase standing resume` | Resume checks and reset accumulated misses                 |

## `sase standing list`

```text
usage: sase standing list [-h] [-f {json,text}]
```

Options:

| Option                         | Description                                             | Default |
| ------------------------------ | ------------------------------------------------------- | ------- |
| `-f FORMAT`, `--format FORMAT` | Output format (default: text) (choices: `json`, `text`) | `text`  |
| `-h`, `--help`                 | show this help message and exit                         | —       |

## `sase standing new`

```text
usage: sase standing new [-h] [job] [-P PROJECT] [-t TITLE] [-y]
```

Pick an enabled job with a standing key, review its last local check, then confirm. If that key was closed, reopen the same task.

Options:

| Option                            | Description                                     | Default |
| --------------------------------- | ----------------------------------------------- | ------- |
| `-h`, `--help`                    | show this help message and exit                 | —       |
| `-P PROJECT`, `--project PROJECT` | Limit choices to this enabled project           | —       |
| `-t TITLE`, `--title TITLE`       | Statement to keep true (prompt if omitted)      | —       |
| `-y`, `--yes`                     | Confirm creation or reopening without prompting | `false` |

Arguments:

| Argument | Description                                 |
| -------- | ------------------------------------------- |
| `job`    | Job name or routine/job (prompt if omitted) |

## `sase standing pause`

```text
usage: sase standing pause [-h] id [-r REASON]
```

Options:

| Option                         | Description                     | Default          |
| ------------------------------ | ------------------------------- | ---------------- |
| `-h`, `--help`                 | show this help message and exit | —                |
| `-r REASON`, `--reason REASON` | Reason shown while paused       | `Paused by user` |

Arguments:

| Argument | Description           |
| -------- | --------------------- |
| `id`     | Standing task bead ID |

## `sase standing resume`

```text
usage: sase standing resume [-h] id
```

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Arguments:

| Argument | Description           |
| -------- | --------------------- |
| `id`     | Standing task bead ID |

Related: [CLI command groups](index.md).
