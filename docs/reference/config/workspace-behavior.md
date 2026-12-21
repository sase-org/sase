---
title: "Workspace configuration behavior"
description: "Configuration for workspace directory layout and lifecycle."
---

# Workspace configuration behavior

Configuration for workspace directory layout and lifecycle.

## workspace

Controls how SASE chooses the physical location of managed workspace checkouts. See
[`docs/reference/agents/workspaces.md`](../agents/workspaces.md#workspace-directory-layout)
for the directory-layout reference and CLI workflows.

```yaml
workspace:
  root: xdg-state # "xdg-state", "adjacent", or an absolute path
  project_key: "" # explicit project-key override; empty = derive from git remote / primary path
  share_git_objects: true # borrow primary Git objects for numbered managed checkouts
  git_mirror_cache: true # per-host bare Git mirror for gh: opens and research sidecars
  git_mirror_cache_max_bytes: 21474836480 # 20 GiB; 0 disables the cap
  git_mirror_cache_idle_ttl_days: 7 # 0 disables idle eviction
  repo_clone_min_free_bytes: 0 # disable free-space checks for on-demand clones
  cleanup_ttl_days: 14 # age threshold for `sase workspace cleanup --stale`
  held_claim_ttl_days: 14 # age threshold for releasing pinned dead workspace claims
```

[Generated reference for `workspace`](repositories.md#workspace)

Platform defaults for the `xdg-state` policy:

| Platform | Managed root                                                                       |
| -------- | ---------------------------------------------------------------------------------- |
| Linux    | `$XDG_STATE_HOME/sase/workspaces` (falls back to `~/.local/state/sase/workspaces`) |
| macOS    | `~/Library/Application Support/sase/workspaces`                                    |
| Windows  | `%LOCALAPPDATA%\sase\workspaces`                                                   |

Numeric identity is the same on every root policy: `#0` is the primary checkout,
`#1`–`#9` are reserved, and managed claim workspaces start at `#10`. See
[`docs/reference/agents/workspaces.md`](../agents/workspaces.md#numeric-identity) for
the full identity model and backup/container/NFS caveats.

For non-adjacent policies, physical checkouts live under
`<managed-root>/<project_key>/<project>_<num>/`. For example,
`workspace.root: /mnt/sase-workspaces` with project key `github.com_org_repo` places
workspace `#10` at `/mnt/sase-workspaces/github.com_org_repo/<project>_10/`. When
`SASE_WORKSPACE_ROOT` is set, it supplies the same `<managed-root>` base for the
process.

Existing adjacent checkouts are not moved automatically by the default. Run
`sase workspace migrate --to xdg-state` to carry existing flat `<primary>_<num>/`
directories into the managed root, or set `workspace.root: adjacent` explicitly to keep
the old sibling layout.

`sase repo open <primary-repo> -w NUM -r "<reason>"` is an explicit preparation command
for a checkout you plan to use outside a normal `sase run` launch. It uses the same root
policy when it materializes the checkout, backs up uncommitted local changes through the
active VCS provider, cleans the checkout, checks out and syncs the provider default
parent revision, and prints the resulting path. For manual scratch work, choose a
claim-range number such as `10`; `#0` is the primary checkout and `#1` through `#9` are
reserved compatibility numbers.

## Free space for on-demand clones

Set `workspace.repo_clone_min_free_bytes` to a nonnegative integer in your user or
machine configuration. For example, `21474836480` requires 20 GiB free. Project settings
cannot override this value.

With a positive floor, `sase repo open` and `sase repo path --ensure` check available
space before each on-demand clone attempt, including staging, retries and fallbacks.
SASE checks the nearest existing ancestor of each destination. If a check fails or space
falls below the floor, the command reports the affected path on stderr and exits without
printing a checkout path. Free space or restore access and retry. Concurrent clones can
pass the same check because the probe reserves no space.

A matching checkout reopens without a disk probe or fetch, even with local changes. An
empty directory inside another repository does not qualify. New on-demand linked and
registered-project clones disable automatic Git maintenance to preserve hardlinked
objects. Ordinary workspace preparation keeps its existing behavior.

## Git mirror cache for gh: opens

The cache serves `gh:` opens from a per-host bare Git mirror by default. Set
`workspace.git_mirror_cache: false` in user or machine configuration to disable it.
Project settings cannot change the switch. `workspace.share_git_objects: false` also
disables the cache.

The cache lives at `$XDG_CACHE_HOME/sase/git-mirrors/v1` (default
`~/.cache/sase/git-mirrors/v1`), mode `0700`. Each remote uses the core identity key
`v1/{provider}/{host}/{owner}/{repo}` with no user or machine component. SASE clones
with `git clone --local`, so the checkout is a standalone repository whose pack files
hardlink the mirror. Live clones stay usable after the mirror is deleted.

If the preferred root is on a different device than the destination, SASE uses
`<managed workspace root>/.git-mirrors/v1`. A cross-device miss, a missing plugin source
hook, a lock timeout, a failed fetch, or Git copying packs instead of hardlinking falls
back to today's standalone `clone_external_repo` path. A free-space floor refusal never
falls back and writes nothing.

The same switch covers research sidecar clones in numbered workspaces. They share the
mirror with `gh:` opens of the same GitHub remote. A cold mirror starts from the primary
research clone's hardlinked objects, then fetches from the real remote, so branches and
tags that exist only in the primary are pruned. Other sidecar roles and the primary
research clone are not served from the mirror. See
[SDD storage](../../contribute/sdd-storage.md) for the clone contract.

`sase disk list` reports each mirror root's total allocated bytes and the bytes with no
hardlinks outside the cache. `sase disk reap` removes idle mirrors after 7 days,
enforces a 20 GiB physical cache cap, and evicts mirrors whose exclusive bytes can
relieve filesystem pressure. Set `workspace.git_mirror_cache_max_bytes` or
`workspace.git_mirror_cache_idle_ttl_days` to `0` to disable that rule.

Source: `src/sase/default_config.yml`, `src/sase/workspace_provider/store.py`

## Related

- [Repositories and version control configuration](repositories.md) — generated
  workspace keys and defaults.
- [Workspaces](../agents/index.md) — workspace lifecycle.
