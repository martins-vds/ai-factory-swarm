# ADR-0109: The file-read gate is `afs-read` over the pinned source checkout

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-24
- Source: M7 (#329), the .NET stand-in's write slice; makes ADR-0015's "file-read gate" concrete

## Context
ADR-0015 says agents read source "only through the file-read gate and only the needed line ranges". The
Analyst and the Migrator repeat it. The design table keeps the gate "as is". Nothing ever said what the gate
was.

On the stand-in's write slice, the Analyst took it to be the GitHub API on the source repository. Every read was
refused (SAML enforcement on the source's organization), and it stopped. Meanwhile the source was already in the
session: `afs-session-setup source` checks out `.migration/source.lock`'s repository at its pinned sha, read-only,
in `.source/`. The rule named a gate that didn't exist, so the agent had to guess one.

## Decision
- **`afs-read`** is the gate. It's a harness tool with only the standard library, reading `.source/` and nothing
  else.
  - `afs-read PATH --lines A-B` prints numbered lines, at most `--max` (200). Without `--lines`, a longer file
    shows its first 200 lines and says to read a range.
  - `afs-read --grep REGEX [PATH...]` locates lines as `path:line: text`, capped the same way.
  - A path outside `.source/` is refused. Each call prints the checkout's commit, and warns if it isn't the sha
    in `.migration/source.lock`.
  - With no checkout, it says to run `afs-session-setup source`.
- The Analyst, the Migrator (and its eval variant), ADR-0015 and the `afs-graph-query` skill name `afs-read` where
  they named the gate.

## Consequences
- The gate is the same in cloud and local sessions. It needs no network or token, so a SAML-protected or private
  source doesn't block reading it.
- The line-range rule is now the tool's default behaviour, not advice.
- Reading the source by other means isn't blocked by a hook. The rule now names a tool that exists.
