# ADR-0093: Local workers default to no sandbox

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-20
- Source: the operator's decision after the LI-01, LI-02 and LI-03 local runs; amends ADR-0080 and ADR-0088

## Context
ADR-0080 made Copilot CLI's sandbox (`sandbox: copilot`) the default. On Linux that sandbox:
- hides the home folder;
- blocks every TCP port on the machine;
- ends background processes;
- needs the socket relay and in-clone toolchain of ADR-0087 and ADR-0088.

No real ticket has run in that mode since the socket redesign. All the local tickets that worked end to end
ran in `sandbox: none`: LI-01's rerun, LI-02, LI-03 and the LI-03 finish. A new install still defaulted to the
hardest mode.

## Decision
`sandbox: none` is the default for new configurations. `copilot`, `distro` and `sbx` stay available by
choice. `check` still warns on every run that a `none` worker runs agents unsandboxed with the user's full
rights. It still refuses while Copilot's saved sandbox setting is on, since that would sandbox the sessions
anyway (ADR-0088).

## Consequences
- A fresh install runs tickets as the tested path does. Existing configurations keep the mode they name.
- The operator who wants isolation chooses `distro`, a dedicated WSL distribution checked by `check`, or
  `copilot`. The guide recommends `distro` on WSL.
