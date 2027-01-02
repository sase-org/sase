---
title: "sase standing"
description: "A standing task names a statement a scheduled job checks."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase standing

Inspect and manage standing tasks across enabled projects

Reference for `sase standing`. Run `sase standing --help` for the exact output on this checkout.

```text
usage: sase standing [-h] {check,list,log,new,pause,resume,start} ...
```

A standing task names a statement a scheduled job checks. With no subcommand, `sase standing` defaults to `sase standing list`. `sase standing log` shows the runs: what each one worked on, which agents did it, how it ended and why. Only a person can create, pause or resume a task. An agent's start becomes a request that a person approves.

Bare `sase standing` defaults to `sase standing list`.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand             | Summary                                                         |
| ---------------------- | --------------------------------------------------------------- |
| `sase standing check`  | Run the check now and print what is false                       |
| `sase standing list`   | Show what each standing task is doing, and which ones need you  |
| `sase standing log`    | Show the runs of one standing task, or what ran since yesterday |
| `sase standing new`    | Create or reopen a configured job's standing task               |
| `sase standing pause`  | Pause new runs and record why                                   |
| `sase standing resume` | Resume checks and reset accumulated misses                      |
| `sase standing start`  | Start a run now, or request one from inside an agent            |

## `sase standing check`

```text
usage: sase standing check [-h] id [-o] [-P PROJECT]
```

Run the job's check now, as a scheduled tick would, and print what is false. This starts no agent and changes nothing. With --observed, print what a job with runs.observe recorded instead.

Options:

| Option                            | Description                                                          | Default |
| --------------------------------- | -------------------------------------------------------------------- | ------- |
| `-h`, `--help`                    | show this help message and exit                                      | —       |
| `-o`, `--observed`                | Print the comparison records of an observing job and the differences | `false` |
| `-P PROJECT`, `--project PROJECT` | Project to use when a job checks several                             | —       |

Arguments:

| Argument | Description                              |
| -------- | ---------------------------------------- |
| `id`     | Standing task bead ID, or the job's name |

## `sase standing list`

```text
usage: sase standing list [-h] [-f {json,text}]
```

Show one line per standing task, what needs you first. The marks are its last ten runs, newest last. Jobs without a task are listed, too. See sase standing log for the runs.

Options:

| Option                         | Description                                             | Default |
| ------------------------------ | ------------------------------------------------------- | ------- |
| `-f FORMAT`, `--format FORMAT` | Output format (default: text) (choices: `json`, `text`) | `text`  |
| `-h`, `--help`                 | show this help message and exit                         | —       |

## `sase standing log`

```text
usage: sase standing log [-h] [id] [-b RUN] [-f {json,text}] [-n LIMIT]
                         [-P PROJECT]
```

Show the runs of a standing task: what each one worked on, its agents, how it ended, and why if it wasn't fixed. Runs of today and yesterday and the newest three have all detail, other runs of the last week have one line, and older ones are counted by month. A failed run whose problem is still there never folds. Without an ID, show today and yesterday for every standing task.

Options:

| Option                            | Description                                             | Default |
| --------------------------------- | ------------------------------------------------------- | ------- |
| `-b RUN`, `--before RUN`          | Show only runs older than this run                      | —       |
| `-f FORMAT`, `--format FORMAT`    | Output format (default: text) (choices: `json`, `text`) | `text`  |
| `-h`, `--help`                    | show this help message and exit                         | —       |
| `-n LIMIT`, `--limit LIMIT`       | The most runs to list one by one (default: 40)          | `40`    |
| `-P PROJECT`, `--project PROJECT` | Project to use when a job checks several                | —       |

Arguments:

| Argument | Description                                                    |
| -------- | -------------------------------------------------------------- |
| `id`     | Standing task bead ID, or the job's name (default: every task) |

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

## `sase standing start`

```text
usage: sase standing start [-h] id [-P PROJECT] -w WHY
```

Check the statement and start a run if it is false. This skips the schedule, the trigger's threshold and the daily limit, but never starts a second run while one is open. Inside an agent it records a request that a person approves, and returns at once.

Options:

| Option                            | Description                              | Default |
| --------------------------------- | ---------------------------------------- | ------- |
| `-h`, `--help`                    | show this help message and exit          | —       |
| `-P PROJECT`, `--project PROJECT` | Project to use when a job checks several | —       |
| `-w WHY`, `--why WHY`             | Why the run should start now (required)  | —       |

Arguments:

| Argument | Description                              |
| -------- | ---------------------------------------- |
| `id`     | Standing task bead ID, or the job's name |

Related: [CLI command groups](index.md).
