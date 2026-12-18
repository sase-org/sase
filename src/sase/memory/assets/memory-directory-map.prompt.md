---
pdf: false
---

# Memory Directory Map Source & Render Record

## Target

- Canonical vector source: `src/sase/memory/assets/memory-directory-map.svg`.
- Packaged raster asset: `src/sase/memory/assets/memory-directory-map.png`.
- Canonical SASE project copy: `sase/memory/assets/memory-directory-map.png`.
- Generated project/home copies: `sase/memory/assets/memory-directory-map.png` below
  each canonical memory root.
- Embedded in generated `sase/memory/README.md` files immediately after the opening
  paragraph.
- Final size: 1600×900 PNG, 8-bit sRGB (no alpha).

## Intended Alt Text

SASE memory architecture showing core notes, memory webs (descriptors with always or
on-demand rosters plus sibling strand directories), and reference notes flowing into
generated instructions, audited on-demand reads, agent turn context, and the
self-updating `sase/memory/README.md`.

## Design & Architecture Alignment

This asset replaces the legacy GPT-Image raster base (which predated memory webs,
retained retired `short`/`long` and `Tier 1`/`Tier 2` vocabulary, and showed retired
project-root `GEMINI.md`/`QWEN.md`/`OPENCODE.md` shims) with a self-contained,
deterministic pure-SVG diagram (`memory-directory-map.svg`).

Architectural decisions reflected:

- `decisions:webs-render-in-their-own-section` — no numbered tier vocabulary; memory
  webs omit `type:` and `parent:` and render in their own `3. Memory Webs` section.
- `decisions:memory-webs` — each web splits into an always-inlined descriptor
  (`<web>.md`, `web: true`) and a sibling strand directory (`<web>/<slug>.md`) whose
  bodies never inline.
- `decisions:rosters-load-on-demand` — web descriptors support `roster_loading: always`
  (full roster inlined, e.g. `glossary`, `task_types`) and `roster_loading: on_demand`
  (pointer to `sase memory read roster:<web>`, e.g. `decisions`).
- `decisions:readable-agents-md` and `decisions:instructions-per-invocation` — compiled
  sections (`1. Core Memory`, `2. Reference Memory`, `3. Memory Webs`) feed both the
  committed `AGENTS.md` (+ `CLAUDE.md` copy at project roots; 4 shims at home roots) and
  per-invocation instruction bundles (`sase instructions render`) delivered through
  explicit adapters. Each root provider call, including recovery calls, renders its own
  bundle at `src/sase/llm_provider/_instruction_boundary.py`.
- `decisions:memory-links-are-authored` — `sase memory read` resolves `[[target]]`
  linked references, `![[target]]` inline expansions, and implicit mentions (e.g.
  `glossary`), logging agent, reason, and Git blob OIDs to `sase memory log`.

## Deterministic Render Pipeline

Typography uses Inter (with DejaVu Sans fallback) and Fira Code (with DejaVu Sans Mono
fallback). Render from the repository root with `rsvg-convert` and ImageMagick 7, then
propagate the project copy via `sase memory init`:

```bash
rsvg-convert -w 1600 -h 900 \
  src/sase/memory/assets/memory-directory-map.svg \
  -o /tmp/memory-directory-map-raw.png
magick /tmp/memory-directory-map-raw.png \
  -strip -colorspace sRGB -depth 8 \
  PNG24:src/sase/memory/assets/memory-directory-map.png
.venv/bin/sase memory init --no-commit
cmp src/sase/memory/assets/memory-directory-map.png \
  sase/memory/assets/memory-directory-map.png
```

## Inspection Checklist

- Full-resolution (1600×900) and GitHub preview (900px-wide) renders confirmed crisp
  typography, high contrast, zero text collisions, and zero crossing connectors.
- All three memory kinds (`Core Notes`, `Memory Webs` with `Descriptor` + `Strands`, and
  `Reference Notes`) are distinct and accurately routed.
- No retired `Tier 1`/`Tier 2`, `short`/`long`, or project-root `GEMINI.md`/`QWEN.md`/
  `OPENCODE.md` labels remain.
- Packaged source and `sase/memory/assets/memory-directory-map.png` are byte-identical.
- Final SHA-256: `558a9b90e8c7be316aca54806acb76d4e0df686fc4e75796a860282f25eef023`.
