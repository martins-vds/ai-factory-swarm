# ADR-0086: Tools are pinned per machine architecture

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: the second local session for synthetic #219 (LI-01), 2026-12-19; amends ADR-0015 and ADR-0085

## Context
The lock pinned one RTK build, `rtk-oss-x86_64-unknown-linux-musl.tar.gz`, the one GitHub's cloud runners use.
The operator's local worker runs in WSL on Windows on ARM (`aarch64`). There `afs-session-setup` installed
that x86_64 binary, `rtk --version` failed with `Exec format error` (no x86 emulation is registered), setup
failed, and the worker handed LI-01 off before Copilot started.

RTK 1.1.0 publishes an ARM build of the same Apache-2.0 edition, `rtk-oss-aarch64-unknown-linux-gnu.tar.gz`.
There is no ARM musl build. The gnu build needs glibc, which WSL distributions and cloud runners have.

## Decision
1. A tool in `skills.lock.json` may carry `assets`, one build per architecture (`x86_64`, `aarch64`). `asset`
   stays as the x86_64 build, which `copilot-setup-steps` installs on cloud runners. `check_lock` refuses an
   unknown architecture, and an `asset` that isn't `assets.x86_64`.
2. Bootstrap copies `assets` into `session-setup.json`. `afs-session-setup rtk` picks the build for
   `platform.machine()`, accepting both spellings of each (`arm64`/`aarch64`, `amd64`/`x86_64`). A machine with
   no pinned build fails the step with its architecture and the pinned ones named, before anything is
   downloaded.
3. A pin without `assets` (a target pinned before this ADR) means x86_64 only.

## Consequences
- Local workers run on ARM machines as well as x86_64 ones.
- Bumping RTK means checking that both builds exist at the new version. `check_lock` doesn't check remotely
  that an asset exists; the local session's setup is the first to try the ARM one.
- Setup prints its progress unbuffered, so the session log shows a failure in the order it happened.

## Amendment (M7, write slice): single-arch images, and cleaning up a failed `up`
- `afs-services`' image platform check (#355) read only manifest *lists*. A single-arch tag has one manifest
  and no list, so the check made no claim and passed it. On the WSL machine (arm64),
  `mssql/server:2022-CU16-ubuntu-22.04` was reported "OK", then `up` failed late with `exec format error`.
  A single manifest's platform is now read from `docker manifest inspect -v` (its `Descriptor.platform`), and a
  pulled image's `Architecture` is the last resort.
- A failed `afs-services up` in `afs-session-setup`'s `services` step now takes the session's own compose
  project down before failing. Nothing else would: the session never starts. The failed run had left behind an
  exited `afs-orchestrator-db-1` and its network.
