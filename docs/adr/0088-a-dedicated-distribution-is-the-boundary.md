# ADR-0088: A dedicated WSL distribution is a local session's boundary

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: probes in the operator's Copilot CLI sandbox (afs-debug#1) and the third LI-01 session; amends
  ADR-0080 and ADR-0085, keeps ADR-0087 for sandboxed sessions

## Context
ADR-0080 put every local session in Copilot CLI's OS sandbox. On Linux, probes showed that sandbox:
- reaches no TCP port on the machine;
- ends whatever a command starts when the command finishes;
- gives the agent its own private, empty home folder: `~/.local`, `~/.m2` and `~/.cache` look missing, and
  writes to `~` never reach the real home.

On top of the sandbox, Copilot itself refuses, unasked, any command whose text names a path outside the working
folder. Each of these needed its own workaround:
- socket files and an `afs-run` listener (ADR-0087);
- the pinned Python installed inside the clone, because the venv linked to an interpreter in the hidden home;
- caches moved into the clone;
- Maven fetching every dependency from inside the sandbox.

The third LI-01 session showed the cost. Setup passed, then every `python` command failed, and the agent handed
off before characterizing anything.

The cloud agent has no OS sandbox. It runs in a disposable runner machine behind a firewall: the machine is the
boundary, and inside it the environment is ordinary.

## Decision
1. **`sandbox: distro`** runs Copilot without `--sandbox`, in a WSL distribution kept only for the worker. Like
   a runner machine, it holds nothing but the worker:
   - its own home;
   - only the worker's `gh` and Copilot sign-ins;
   - no SSH keys, other repos or personal files.
2. **The distribution must not reach Windows.** `[automount] enabled=false` and `[interop] enabled=false` in
   its `/etc/wsl.conf`. `afs-worker check` refuses to claim work in distro mode while Windows drives are
   mounted or interop is on. A plain Linux machine or VM passes; nothing there can tell more.
   It also refuses while Copilot's saved setting (`sandbox.enabled` in `~/.copilot/settings.json`) is on:
   that setting sandboxes every session even without `--sandbox`, and no flag turns it off for one run.
3. **Copilot's own permission checks stay:** `--allow-all-tools` for non-interactive runs, its path checks
   bounded to the working folder, `--no-ask-user`.
4. **Each session reaches its services by port.** `afs-session-setup --isolate NAME --reach ports` keeps the
   session's own compose project and publishes each port again on a free loopback port Docker picks
   (`ports: !override ["127.0.0.1::<container port>"]`). It writes that port into the session's environment;
   only variables named like a port are rewritten. Parallel sessions don't clash, and nothing listens beyond
   loopback.
5. **`sandbox: none`** runs the same way as `distro` (no `--sandbox`, services by port) without the isolation
   checks, for a machine where the operator knowingly accepts agents running with their full rights, such as a
   development distribution. `check` still refuses while Copilot's saved sandbox setting is on, since that
   would sandbox every session anyway, and it warns on every run that nothing checks what agents can reach.
6. **`sandbox: copilot` stays as it was**, with ADR-0087's sockets. The in-clone Python and cache folders
   apply only there, behind `--reach sockets`. A venv whose interpreter resolves outside the clone fails setup
   in that mode, before the agent starts.

## Consequences
- In a distro session, localhost services, uv's Python, `~/.m2`, Playwright's browsers and background
  processes behave as they do on a runner. No relay, socket or listener is involved.
- The agent has full rights inside the distribution. That is acceptable only because the distribution holds
  nothing else, which the worker can check only in part (drives and interop). The operator keeps it that way.
- Docker in the distribution is root-equivalent inside it. That matches the runner's model, where the agent
  can also run Docker.
- Setting up the distribution is a one-time step, in docs/local-workers.md.
