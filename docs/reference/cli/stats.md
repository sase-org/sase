---
title: "sase stats"
description: "Show Admin Center Statistics views from the command line."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase stats

Show Admin Center Statistics views from the command line.

Reference for `sase stats`. Run `sase stats --help` for the exact output on this checkout.

```text
usage: sase stats [-h] {project,usage} ...
```

Show Admin Center Statistics views from the command line. Bare `sase stats` lists implemented views. There are no stubs.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand           | Summary                                                                                                                          |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `sase stats project` | Show the Admin Center Statistics → Projects view: what each project produced, how big its code is, and this machine's agent runs |
| `sase stats usage`   | Show subscription allowance history and current windows                                                                          |

## `sase stats project`

```text
usage: sase stats project [-h] [-D] [-F | -N] [-f {json,markdown,rich}]
                          [-g {language,model,patch,project,repo}] [-j]
                          [-p PROJECT] [-r RANGE]
```

Show the Admin Center Statistics → Projects view: what each project produced (commits and committed plans, and which provider/model produced them), how big and how old its code is, and this machine's agent runs. Each run first checks every code repo's origin and fetches only the default branches that are behind; it never touches files, local branches, or the checkout. A repo that cannot be confirmed is named in the closing status line, and every commit total that includes it is marked ≥; the exit status stays 0. The last line is the runtime. Output and code facts come from each code repo's default branch and match on every machine; run facts come from this machine's run log and say so. Same loader and definitions as the TUI tab, which reads local copies without checking origin. Ranges longer than 25 hours also report commits per elapsed 24-hour day, clamped to the first commit's local day and using a one-day minimum denominator; shorter ranges hide pace. Its zero-based sparkline maps quiet days to the baseline and rising activity to taller glyphs; long ranges average into ISO weeks, months, quarters, then years, grouping years into N-year averages past the cell cap. JSON exposes pace at .data.projects[].output.pace, .data.portfolio.output.pace, and .data.projects[].repos[].output.pace; the origin check is at .freshness and the runtime at .timing.

Options:

| Option                               | Description                                                                                                                                                     | Default |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| `-F`, `--fetch`                      | Fetch every code repo's default branch, even one that looks current, and wait up to 30s for each origin (default: wait up to 5s, and fetch only what is behind) | `false` |
| `-f FORMAT`, `--format FORMAT`       | Output format (default: rich) (choices: `json`, `markdown`, `rich`)                                                                                             | —       |
| `-g GROUP_BY`, `--group-by GROUP_BY` | Breakdown table, like the TUI's g key (default: project for several projects, model for one) (choices: `language`, `model`, `patch`, `project`, `repo`)         | —       |
| `-h`, `--help`                       | show this help message and exit                                                                                                                                 | —       |
| `-D`, `--include-disabled`           | Also include disabled projects when no -p is given                                                                                                              | `false` |
| `-j`, `--json`                       | Shorthand for --format json                                                                                                                                     | `false` |
| `-N`, `--no-fetch`                   | Skip the origin check; count from local copies, however old                                                                                                     | `false` |
| `-p PROJECT`, `--project PROJECT`    | Project name, alias, key, or +tag; repeatable (default: every enabled project)                                                                                  | —       |
| `-r RANGE`, `--range RANGE`          | today, yesterday, 24h, 7d, 30d, 90d, all, Nh/Nd/Nw, YYYY-MM, YYYY-MM-DD, START..END, or START.. (default: 7d, the TUI default)                                  | —       |

## `sase stats usage`

```text
usage: sase stats usage [-h] [-D] [-f {json,markdown,rich}]
                        [-g {all,session,weekly}] [-j] [-p PROVIDER]
                        [-r RANGE] [-w WINDOW]
```

Show offline provider subscription allowance history. One -p selects a provider Drilldown; repeated -p values filter the Overview. This report never probes providers or applies the Project filter.

Options:

| Option                               | Description                                                                                                   | Default |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------- | ------- |
| `-f FORMAT`, `--format FORMAT`       | Output format (default: rich) (choices: `json`, `markdown`, `rich`)                                           | —       |
| `-g GROUP_BY`, `--group-by GROUP_BY` | Overview lens: weekly, session, or all windows (choices: `all`, `session`, `weekly`)                          | —       |
| `-h`, `--help`                       | show this help message and exit                                                                               | —       |
| `-D`, `--include-disabled`           | Also include history for providers outside current eligibility                                                | `false` |
| `-j`, `--json`                       | Shorthand for --format json                                                                                   | `false` |
| `-p PROVIDER`, `--provider PROVIDER` | Provider id; repeat to filter several providers                                                               | —       |
| `-r RANGE`, `--range RANGE`          | today, yesterday, 24h, 7d, 30d, 90d, all, Nh/Nd/Nw, YYYY-MM, YYYY-MM-DD, START..END, or START.. (default: 7d) | —       |
| `-w WINDOW`, `--window WINDOW`       | Window key; repeatable                                                                                        | —       |

Related: [CLI command groups](index.md).
