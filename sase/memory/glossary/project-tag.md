---
keyword: Project Tag
aliases:
  - macro project tag
  - project tags
---

A project tag is the `+<project>` word naming the [[glossary:sase-project]] an agent
runs in. It resolves by key, name, or alias, case-insensitively, against unique names,
then expands to the project's VCS macro ref and shares its backend. A tag may also name
a configured project that is not registered yet; the first launch sets it up before the
agent starts. It is the default spelling; `#gh:`/`#git:` remain for Patches,
`owner/repo`, `@agent`, and new projects that are not configured. Two or more project
tags separated only by whitespace at the start of a prompt segment form a cluster and
run the prompt once per project. A tag directly after an anchored tag is anchored too
and must resolve. Project tags render in the project's accent, like the chip.
