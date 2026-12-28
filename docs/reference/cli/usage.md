---
title: "sase usage"
description: "Inspect cached provider subscription-usage observations and submit explicit refreshes."
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase usage

Inspect and refresh cached LLM subscription usage

Reference for `sase usage`. Run `sase usage --help` for the exact output on this checkout.

```text
usage: sase usage [-h] {list,pace,refresh} ...
```

Inspect cached provider subscription-usage observations and submit explicit refreshes. Running `sase usage` defaults to `sase usage list`. Both list and pace work offline. Use `sase usage refresh` to submit bounded refresh work.

Bare `sase usage` defaults to `sase usage list`.

Options:

| Option         | Description                     | Default |
| -------------- | ------------------------------- | ------- |
| `-h`, `--help` | show this help message and exit | —       |

Subcommands:

| Subcommand           | Summary                                                  |
| -------------------- | -------------------------------------------------------- |
| `sase usage list`    | List cached subscription usage without probing providers |
| `sase usage pace`    | Preview size alias picks from cached weekly allowances   |
| `sase usage refresh` | Submit explicit subscription-usage refresh work          |

## `sase usage list`

```text
usage: sase usage list [-h] [-j] [-P] [-p PROVIDER] [-v]
```

Render the cached subscription-usage snapshot. This command is strictly offline and does not start AXE, log in, or call provider CLIs. Missing observations are reported as data.

Options:

| Option                               | Description                                          | Default |
| ------------------------------------ | ---------------------------------------------------- | ------- |
| `-h`, `--help`                       | show this help message and exit                      | —       |
| `-j`, `--json`                       | Emit one stable JSON document                        | `false` |
| `-P`, `--plain`                      | Emit undecorated line-oriented text                  | `false` |
| `-p PROVIDER`, `--provider PROVIDER` | Filter to one provider; repeatable                   | —       |
| `-v`, `--verbose`                    | Show source, diagnostic, and exact timestamp details | `false` |

## `sase usage pace`

```text
usage: sase usage pace [-h] [-j] [-P] [-p PROVIDER]
```

Show cached weekly allowances, even-pace marks and why pacing would choose each size's model. The preview respects provider disables, ignores alias overrides and temporary provider priority, and marks sizes you control. It works even with `llm_provider.pacing.enabled` off. It never refreshes usage or changes routing. The actual choice is made when the agent starts.

Options:

| Option                               | Description                                                                                        | Default |
| ------------------------------------ | -------------------------------------------------------------------------------------------------- | ------- |
| `-h`, `--help`                       | show this help message and exit                                                                    | —       |
| `-j`, `--json`                       | Emit one stable JSON document                                                                      | `false` |
| `-P`, `--plain`                      | Emit undecorated line-oriented text                                                                | `false` |
| `-p PROVIDER`, `--provider PROVIDER` | Limit provider rows only. Repeat to show more providers. Size picks still consider every provider. | —       |

## `sase usage refresh`

```text
usage: sase usage refresh [-h] [-b] [-j] [-P] [-p PROVIDER] [-v]
```

Submit bounded durable refresh work for provider subscription usage. By default this waits for submitted or joined work and then renders the refreshed cache. Use --background to return after submission.

Options:

| Option                               | Description                                            | Default |
| ------------------------------------ | ------------------------------------------------------ | ------- |
| `-b`, `--background`                 | Submit or join refresh work and return without waiting | `false` |
| `-h`, `--help`                       | show this help message and exit                        | —       |
| `-j`, `--json`                       | Emit one stable JSON document                          | `false` |
| `-P`, `--plain`                      | Emit undecorated line-oriented text                    | `false` |
| `-p PROVIDER`, `--provider PROVIDER` | Filter to one provider; repeatable                     | —       |
| `-v`, `--verbose`                    | Show source, diagnostic, and exact timestamp details   | `false` |

Related: [CLI command groups](index.md).
