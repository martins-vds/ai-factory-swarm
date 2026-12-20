# ADR-0090: Legacy builds run in a writable copy of the pinned source

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: the first complete local LI-01 session (synthetic #224); keeps ADR-0055

## Context
Setup checks the pinned legacy source out read-only into `.source` (ADR-0055). Building the legacy app writes
build outputs into its folder. In LI-01 the Characterizer copied `.source/legacy` to a temporary folder;
`copytree` kept the read-only bits, and the Maven build failed with "Cannot create resource output directory".
The agent then made the copy writable in its own code. Nothing in the harness said how to build the legacy
app, so each agent improvises, in cloud and local sessions alike.

## Decision
1. `afs-source-copy DEST` (installed in targets) copies the pinned source's own folder
   (`.source/<path from source.lock>`) to a new folder. It leaves out version control and the stack packs'
   build outputs (`session-setup.json`), and makes every copied file and folder writable by the user. It
   refuses a destination that exists, and prints the destination.
2. The Characterizer's rules say to build and run the legacy app only in such a copy, never in `.source`, and
   never to change `.source`'s file modes.

## Consequences
- `.source` stays read-only and pristine. Every build starts from the pinned files, without stale build
  outputs.
- Characterization code calls one tool instead of carrying its own copy-and-chmod.
