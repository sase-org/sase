---
title: Structured Agentic Software Engineering
description:
  Run, review, and land work from parallel coding agents in one terminal workspace.
hide:
  - navigation
  - toc
---

<div class="sase-home">

<section class="sase-hero">
  <div class="sase-hero__copy">
    <p class="sase-kicker">
      <span class="sase-kicker__code">SASE</span>
      <span class="sase-kicker__sep" aria-hidden="true">&middot;</span>
      <span class="sase-kicker__full">Structured Agentic Software Engineering</span>
    </p>

    <h1>Run a team of coding agents. Keep every change reviewable.</h1>

    <p class="sase-lede">
      SASE runs Claude Code, Codex, and other agent CLIs in parallel,
      isolated workspaces, and lets you track, review, and land their work from one
      terminal UI.
    </p>

    <p class="sase-pill">Alpha &middot; Linux &amp; macOS &middot; needs one authenticated agent CLI</p>

<!-- BEGIN GENERATED: install-command -->
<p class="sase-install-command">Install with <code>uv tool install "sase>=0.18"</code></p>
<!-- END GENERATED: install-command -->

```bash
uv tool install "sase>=0.18"
sase doctor
sase tui
```

    <div class="sase-actions">
      <a class="md-button md-button--primary" href="start/first-run/">Run your first agent (15 min)</a>
      <a class="md-button" href="concepts/">How SASE works</a>
    </div>

  </div>

  <figure class="sase-hero__visual">
    <video controls preload="none" poster="images/blog/sase_ace_multi_model_fanout_still.png" aria-label="One GitHub prompt fans out to three live Claude, Codex, and Antigravity agents in isolated workspaces, supervised from sase's TUI">
      <source src="videos/sase_ace_multi_model_fanout.mp4" type="video/mp4" />
      One prompt fans out to parallel agents in isolated workspaces, supervised from
      sase's TUI.
    </video>
    <figcaption>One prompt, three live agents, three models — supervised from one terminal UI.</figcaption>
  </figure>
</section>

<section class="sase-acronym-band" aria-labelledby="sase-acronym-label">
  <figure class="sase-acronym">
    <div class="sase-acronym__header">
      <p id="sase-acronym-label" class="sase-acronym__eyebrow">What SASE stands for</p>
      <p class="sase-acronym__pronunciation">pronounced <em>&ldquo;sassy&rdquo;</em></p>
    </div>

    <div class="sase-acronym__diagram">
      <div class="sase-acronym__monogram" aria-hidden="true">
        <span class="sase-acronym__key sase-acronym__key--1">S</span>
        <span class="sase-acronym__key sase-acronym__key--2">A</span>
        <span class="sase-acronym__key sase-acronym__key--3">S</span>
        <span class="sase-acronym__key sase-acronym__key--4">E</span>
      </div>

      <svg
        class="sase-acronym__bus"
        viewBox="0 0 1000 52"
        preserveAspectRatio="none"
        aria-hidden="true"
        focusable="false"
      >
        <path
          class="sase-acronym__rail sase-acronym__rail--1"
          d="M 395 0 V 14 Q 395 20 385 20 H 135 Q 125 20 125 26 V 52"
        />
        <path
          class="sase-acronym__rail sase-acronym__rail--2"
          d="M 465 0 V 28 Q 465 34 455 34 H 385 Q 375 34 375 40 V 52"
        />
        <path
          class="sase-acronym__rail sase-acronym__rail--3"
          d="M 535 0 V 28 Q 535 34 545 34 H 615 Q 625 34 625 40 V 52"
        />
        <path
          class="sase-acronym__rail sase-acronym__rail--4"
          d="M 605 0 V 14 Q 605 20 615 20 H 865 Q 875 20 875 26 V 52"
        />
      </svg>

      <div class="sase-acronym__pillars" role="list">
        <div class="sase-acronym__item sase-acronym__item--1" role="listitem">
          <div class="sase-acronym__card">
            <div class="sase-acronym__head">
              <span class="sase-acronym__badge" aria-hidden="true">S</span>
              <dfn class="sase-acronym__word"><span class="sase-acronym__initial">S</span>tructured</dfn>
            </div>
            <p class="sase-acronym__desc">Durable plans, beads, and isolated workspaces.</p>
          </div>
        </div>
        <div class="sase-acronym__item sase-acronym__item--2" role="listitem">
          <div class="sase-acronym__card">
            <div class="sase-acronym__head">
              <span class="sase-acronym__badge" aria-hidden="true">A</span>
              <dfn class="sase-acronym__word"><span class="sase-acronym__initial">A</span>gentic</dfn>
            </div>
            <p class="sase-acronym__desc">Parallel coding agents from reusable prompts.</p>
          </div>
        </div>
        <div class="sase-acronym__item sase-acronym__item--3" role="listitem">
          <div class="sase-acronym__card">
            <div class="sase-acronym__head">
              <span class="sase-acronym__badge" aria-hidden="true">S</span>
              <dfn class="sase-acronym__word"><span class="sase-acronym__initial">S</span>oftware</dfn>
            </div>
            <p class="sase-acronym__desc">Real repos, clean diffs, and reviewable Patches.</p>
          </div>
        </div>
        <div class="sase-acronym__item sase-acronym__item--4" role="listitem">
          <div class="sase-acronym__card">
            <div class="sase-acronym__head">
              <span class="sase-acronym__badge" aria-hidden="true">E</span>
              <dfn class="sase-acronym__word"><span class="sase-acronym__initial">E</span>ngineering</dfn>
            </div>
            <p class="sase-acronym__desc">Reviewed, verified, and repeatable work that lands.</p>
          </div>
        </div>
      </div>
    </div>

  </figure>
</section>

<section class="sase-section">
  <p class="sase-section__eyebrow">What SASE gives you</p>

  <h2>One place to run agents and land their work</h2>

  <div class="sase-card-grid sase-card-grid--four">
  <article class="sase-card">
  <h3>Parallel, isolated runs</h3>

  <p>
    Each agent works in its own workspace, so parallel runs never clash.
  </p>

<a href="concepts/agents/">How agents run</a>

  </article>

  <article class="sase-card">
  <h3>Supervise from one TUI</h3>

  <p>
    Follow prompts, status, diffs, and results from one terminal interface.
  </p>

<a href="concepts/">How SASE works</a>

  </article>

  <article class="sase-card">
  <h3>Durable, reviewable work</h3>

  <p>
    Outcomes, plans, and changes stay recorded and reviewable across runs.
  </p>

<a href="concepts/work-units/">How work is tracked</a>

  </article>

  <article class="sase-card">
  <h3>Reusable prompts and automation</h3>

  <p>
    Turn repeated instructions into macros and let scheduled work run itself.
  </p>

<a href="concepts/prompts/">How prompts grow</a>

  </article>
  </div>
</section>

<section class="sase-section">
  <p class="sase-section__eyebrow">How these docs are organized</p>

  <h2>Pick the door that matches your goal</h2>

  <div class="sase-card-grid sase-card-grid--four">
  <article class="sase-card">
  <h3>Learn</h3>

  <p>Walk the path from install to first landed change.</p>

<a href="start/">Get started</a>

  </article>

  <article class="sase-card">
  <h3>Do</h3>

  <p>Solve one goal at a time, from setup to recovery.</p>

<a href="guides/">Guides</a>

  </article>

  <article class="sase-card">
  <h3>Understand</h3>

  <p>Learn the ideas behind agents, work units, and landing.</p>

<a href="concepts/">Concepts</a>

  </article>

  <article class="sase-card">
  <h3>Look up</h3>

  <p>Find a flag, key, keybinding, or term when you need it.</p>

<a href="reference/">Reference</a>

  </article>
  </div>
</section>

<section class="sase-section sase-footer-row">
  <p>
    <a href="blog/">Blog</a>
    &middot;
    <a href="/downloads/sase-handbook.pdf">Handbook (PDF)</a>
    &middot;
    <a href="contribute/acknowledgements/">Acknowledgements</a>
  </p>
</section>

</div>
