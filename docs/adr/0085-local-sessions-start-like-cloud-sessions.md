# ADR-0085: Local sessions start like cloud sessions, from one setup script

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: the first real local session (synthetic #219, LI-01), 2026-12-19; extends ADR-0080, ADR-0081, ADR-0016

## Context
The first real local session ended before doing any work. Its RTK hook exited 127: `rtk` wasn't on the
sandbox's PATH, so every tool call was denied. RTK was only the first gap. A cloud session runs
`copilot-setup-steps` first, and a local session got none of it:
- the pinned source, read-only in `.source`;
- RTK;
- Python with the harness packages and the target's dev requirements;
- the test services (the database);
- the data snapshot;
- Understand Anything.

The hooks run `python3`, and `afs-cost-hook` needs pyyaml.

There is a second problem. On Linux, Copilot CLI's sandbox cannot reach the machine's localhost, and the target's
services publish on `127.0.0.1` only. The operator's probe showed that a sandboxed session with **Allow local
network** on reaches a server on a non-loopback address of the machine.

Two more facts from the target:
- Its test database uses trust authentication, which is acceptable only while nothing outside the machine can
  reach it.
- Parallel local sessions would share one compose project and fight over port 5432.

## Decision
1. **One script prepares every session.** `tools/afs-session-setup` (installed in targets) has these steps:
   `source`, `rtk`, `python`, `services`, `snapshot`, `understand` (`all` runs them in that order), plus `down`.
   - Cloud `copilot-setup-steps` runs `services snapshot understand` through it.
   - A local session runs `all`.
   - The steps that must exist before bootstrap stay native Actions steps in the cloud: checking out the source
     with the job's token, RTK, setup-python and pip.
2. **Both read the same pins.** Bootstrap writes `.migration/harness/session-setup.json` from the same lock and
   profile it fills `copilot-setup-steps` from:
   - RTK repo, version and asset;
   - the profile's Python;
   - the harness pip packages;
   - Understand Anything's commit and patches;
   - the packs' source build outputs.

   `installed.json` drift-checks the pins, and a test checks that the pins and the workflow agree.
3. **A local session keeps its tools inside the clone.** RTK goes in `.afs-local/bin` and a uv venv with the
   pinned Python in `.afs-local/venv`, both git-excluded.
   - Setup writes `session.env` and `session.path` to the session's log folder.
   - The session process starts the agent with these: the venv first on the PATH, then RTK. So the hooks'
     `python3` is the venv's.
   - Nothing needs root. The only thing kept in the user's home is Playwright's browser cache, shared by sessions
     so each doesn't download a browser again.
   - The worker's preflight requires `uv`.
4. **Local services are the session's own and listen on no machine interface.**
   - `--isolate NAME` starts the services as compose project `afs-NAME`. The project uses an overlay that resets
     their published ports (`ports: !reset []`, Docker Compose 2.24 or later).
   - The session reaches each service at its container address. In `services.env`:
     - a loopback host becomes that address;
     - a published port becomes the container port.
   - `AFS_SERVICES_ENDPOINTS` (`service=host:port`) lets `afs-services check`, which can't reach Docker from
     inside the sandbox, check by connecting to each port.
   - When two services publish ports, one loopback host in `services.env` is ambiguous, so setup refuses it.
     Each service needs its own host variable.
5. **Setup fails closed and cleans up.**
   - Any failed step is reported; the agent never starts and the ticket is handed off.
   - The session process takes the services down after the agent exits, including when it is stopped: SIGTERM
     exits through `finally`.
   - A target whose harness predates the script hands off with "re-pin its harness".

## Consequences
- Local and cloud sessions get the same tools, at the same versions, from the same file. A change to the setup
  lands in both.
- The operator turns on **Allow local network** in `/sandbox config`, once per machine. The sandbox treats the
  container address as local network.
- Local sessions need Docker. The address must be reachable from the machine itself: true for Docker Engine
  inside the WSL distribution. With Docker Desktop, the operator's probe decides whether this works.
- Stack tools that cloud runners preinstall are the machine's job: for the synthetic target, JDK 17 and Maven.
  The docs list them.
- A worker killed with SIGKILL can leave an `afs-*` compose project behind; `docker compose ls` shows it.
- Local workers take tickets on bootstrapped targets only.
