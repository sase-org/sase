---
title: "sase questions"
description: "Ask the user questions (used by /sase_questions skill)"
---

<!-- generated, do not edit; source: argparse tree (tools/render_cli; run just fix to regenerate) -->

# sase questions

Ask the user questions (used by /sase_questions skill)

Reference for `sase questions`. Run `sase questions --help` for the exact output on this checkout.

```text
usage: sase questions [-h]
                      [-F {authority,destructive,other,physical,preference,scope,secret,spending}]
                      questions_json
```

Options:

| Option                                                       | Description                                                                                                                                                                                  | Default |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| `-F FORWARD_CATEGORY`, `--forward-category FORWARD_CATEGORY` | Consent-boundary category when a floor successor re-asks. Omit to record unspecified (choices: `authority`, `destructive`, `other`, `physical`, `preference`, `scope`, `secret`, `spending`) | —       |
| `-h`, `--help`                                               | show this help message and exit                                                                                                                                                              | —       |

Arguments:

| Argument         | Description                                                          |
| ---------------- | -------------------------------------------------------------------- |
| `questions_json` | JSON string containing questions; see /sase_questions for the schema |

Related: [CLI command groups](index.md).
