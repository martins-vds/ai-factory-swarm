# ADR-0114: Skills live under `.agents/skills`, with `.claude/skills` links

Status: accepted (M7, 2026-12-30)

## Context
Bootstrap installed the harness's skills under `.github/skills/`, a location only GitHub Copilot reads. On the
stand-in's decision map, the operator's Claude Code session couldn't load `research`, `grilling` or
`domain-modeling` with its Skill tool. It had to read each SKILL.md by hand. The operator wants one
location that more agent harnesses read (Codex, Claude Code, GitHub Copilot and others) rather than a
Copilot-only folder.

## Decision
1. **One copy under `.agents/skills/<name>/`.** It is harness-owned and replaced whole on every bootstrap, as
   `.github/skills/` was. GitHub Copilot and other agents read it.
2. **`.claude/skills/<name>` is a relative symbolic link** to `../../.agents/skills/<name>`, one per harness skill,
   for Claude Code. Bootstrap manages only its own links: a link it made for a skill it no longer installs
   is removed, and anything else in `.claude/skills/` (a repo's own Claude skills) is kept. A folder of the
   repo's own with a harness skill's name stops bootstrap with the reason.
3. **The old `.github/skills/` copy is removed** on the next bootstrap, since it stays in the published paths
   with nothing staged.
4. **The drift check covers the links.** `installed.json` records each link as `kind: skill-link` with its
   target. `check_installed.py` reports a link that is missing or points elsewhere. A checkout without symlink
   support (Windows with `core.symlinks=false`) writes the target as a small file, which counts as the same link.

## Consequences
- A re-pin PR moves every skill from `.github/skills/` to `.agents/skills/` and adds the links: a large but
  mechanical diff.
- Pinned-file guidance (`afs-instructions`) and `check_inputs`' skill-relative lookups name `.agents/skills/`.
  `check_inputs` still reads `.github/skills/` for a target that hasn't been re-pinned yet.
