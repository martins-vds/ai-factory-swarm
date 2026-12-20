# Local workers (ADR-0080)

A local worker runs on your own machine (for example WSL). It picks up tickets labelled `afs:worker:local` and
runs each one in Copilot CLI's local sandbox. The machine doesn't clone the harness: the worker ships as a small
release archive (`afs-worker-X.Y.Z.tar.gz`). It runs in its own uv virtual environment with a pinned Python, so
the Python installed on the machine doesn't matter. Targets need nothing installed. One worker serves several
targets.

The archive holds:
- `afs-worker` (the worker) and `afs_trace.py`;
- `afs-worker.sh` (install, setup, run, update);
- `requirements.txt` (pinned);
- `VERSION`;
- this page, as `README.md`.

## Prerequisites (once per machine)

On Ubuntu under WSL:

```bash
# Sandbox and tools. Copilot CLI's sandbox on Linux needs bubblewrap 0.5+ and slirp4netns on the PATH.
sudo apt install -y git bubblewrap slirp4netns
bwrap --version; slirp4netns --version

# uv: provides the worker's Python. No system Python needed.
curl -LsSf https://astral.sh/uv/install.sh | sh

# GitHub CLI, signed in as the account the worker acts for (for now, the operator): https://cli.github.com
gh auth login
gh auth setup-git            # git clone and the session's final push use these credentials

# Copilot CLI, signed in once
npm install -g @github/copilot
copilot                                  # /login, then /exit

# Docker, for the target's test services (Docker Engine in the distribution, or Docker Desktop's WSL
# integration). Compose 2.24 or later.
docker version; docker compose version

# What the target's stack needs, that cloud runners preinstall. For the synthetic target (Java 17, Maven):
sudo apt install -y openjdk-17-jdk maven
```

Each session prepares its own clone with `afs-session-setup`, as a cloud session does (ADR-0085): the pinned
source read-only in `.source`, RTK and a uv venv with the pinned Python under the clone's `.afs-local/`, and the
test services as the session's own compose project.

### A dedicated distribution (`sandbox: distro`, recommended on WSL, ADR-0088)

Copilot CLI's sandbox on Linux hides the home folder, blocks every TCP port on the machine and ends background
processes, so most of a session's tools need workarounds there. A WSL distribution kept only for the worker is
the simpler boundary, the way a runner machine is for the cloud agent.

1. In Windows PowerShell: `wsl --install -d Ubuntu-24.04 --name afs`, and create its user when asked.
2. In the new distribution, write `/etc/wsl.conf` (e.g. `sudo nano /etc/wsl.conf`) with your user name:

   ```ini
   [boot]
   systemd=true

   [automount]
   enabled=false
   mountFsTab=false

   [interop]
   enabled=false
   appendWindowsPath=false

   [user]
   default=<your user name>
   ```
3. In PowerShell: `wsl --terminate afs`, then open the distribution again. `/mnt/c` is gone and Windows programs
   no longer start from it. `afs-worker check` refuses to claim work otherwise.
4. Install only what the worker needs:
   - the prerequisites above, with Docker Engine inside the distribution (`docker.io` and
     `docker-compose-v2`, your user in the `docker` group);
   - uv, gh and Copilot CLI;
   - the target's stack, such as a JDK and Maven;
   - the worker.

   Then sign in: `gh auth login`, `gh auth setup-git`, and `/login` in `copilot`. Nothing else lives there: no
   SSH keys, other repos or personal files, since agents run with full rights inside it.
5. Turn Copilot's saved sandbox setting off in this distribution: `copilot`, then `/sandbox disable`. A saved
   `sandbox.enabled` sandboxes every session even without `--sandbox`, so `check` refuses distro mode while
   it's on.
6. `afs-worker configure --sandbox distro`, then `afs-worker check`.

The distribution can't open a Windows browser for sign-ins, since interop is off. `gh auth login` prints a code
to enter at github.com/login/device in any browser.

### No sandbox (`sandbox: none`)

`none` runs sessions as `distro` does, without the distribution checks: agents run with your full rights and can
reach anything you can, Windows drives included on WSL. Use it only where you accept that, such as a machine
used for developing the harness. `check` warns on every run, and still refuses while Copilot's saved sandbox
setting is on (`copilot`, then `/sandbox disable`).

### Copilot's sandbox settings (`sandbox: copilot`, once, interactively)

These settings are per user and per machine (the `sandbox` key of `~/.copilot/settings.json`). The worker passes
`--sandbox` on every session anyway, so a session is sandboxed whatever the saved setting. Start `copilot` and
run `/sandbox config`:
- **Credentials:** keep git and `gh` authentication on. The agent pushes and opens its PR through the credential
  proxy, and never sees the token.
- **Network:** keep outbound connections allowed. If you add an allow-list, include `github.com` and
  `api.github.com`. "Allow local network" isn't needed: on Linux the sandbox reaches no TCP port on the
  machine even with it on, so a session reaches its test services through socket files in its folder
  (ADR-0087).
- **Bypass:** turn **Allow sandbox bypass** off. Bypass requests are on by default, and an approved bypass skips
  credential masking. With nobody there to approve, a blocked command must fail, not wait.

Then `/sandbox status` shows the result.

Don't keep an `afs-*` custom agent in `~/.copilot/agents`. Copilot CLI uses a user-level agent over the target's
one of the same name, so the worker refuses to start while one is there.

## Install

Installing needs no sign-in: the installer and the release are public, and uv's downloads are anonymous. Only
working does. `afs-worker check`, which the installer runs last, names each missing sign-in and the command that
fixes it:
- **gh:** claiming, leasing and relabelling are writes (`gh auth login`).
- **git:** the session's clone and its final push use these credentials (`gh auth setup-git`).
- **Copilot CLI:** it uses `copilot login`, else gh's token. A classic PAT (`ghp_`) in `COPILOT_GITHUB_TOKEN`,
  `GH_TOKEN` or `GITHUB_TOKEN` would override both and fail, so check reports it.


One line, like uv's installer. It downloads a release, checks its SHA-256, installs it into a folder of your
choice, and puts that folder on your PATH:

```bash
curl -LsSf https://raw.githubusercontent.com/martins-vds/ai-factory-swarm/main/tools/install-afs-worker.sh \
  | bash -s -- --tag afs-worker-v0.1.0 --dir ~/.afs-worker --target martins-vds/ai-factory-synthetic-target
source ~/.bashrc
```

| Option | Default |
|---|---|
| `--tag` (`afs-worker-vX.Y.Z`, `vX.Y.Z` or `X.Y.Z`) | the latest afs-worker release |
| `--dir` (releases, venv, config and `bin/` live here) | `~/.afs-worker` |
| `--repo` | `martins-vds/ai-factory-swarm` |
| `--no-path` | the installer edits `~/.bashrc` |

- **Settings:** any other option goes to the worker's setup (see Configure): `--worker-id`, `--target`,
  `--unattended` and so on. Setup's questions read your terminal even through the pipe, and Enter keeps the
  default. With no terminal (CI, cron), setup takes the defaults.
- **`~/.bashrc`:** the installer keeps one marked block there. It adds `<folder>/bin` to the PATH and exports
  `AFS_WORKER_HOME`. Reinstalling into another folder replaces the block rather than adding a second.
- **Downloads:** it uses `curl` (the repository is public), and falls back to `gh` for a private `--repo`.
- **Upgrades:** run it again with a newer tag. It upgrades in place and keeps your settings, as `afs-worker update`
  does.
- **Last step:** it runs `afs-worker check`.

`install` does the following:
- copies the release to `<folder>/releases/<version>` and points `<folder>/current` at it;
- links `<folder>/bin/afs-worker`;
- runs `setup`, which runs `uv python install 3.12`, builds a venv at `~/.afs-worker/venv` on that Python, installs
  the pinned requirements, then configures.

## Configure

Setup writes `~/.afs-worker/config.yaml`, the way a GitHub runner's `config.sh` takes its settings: each setting
can be given as an option. A setting not given is asked for when you install at a terminal; Enter takes the
value in brackets. A silent install (`--unattended`, or no terminal) never asks. Every setting not given then keeps
its configured value, or takes the default.

| Setting | Option | Default |
|---|---|---|
| Worker ID (appears in lease labels; `[a-z0-9-]`, at most 20) | `--worker-id` | this machine's hostname, made valid (`DESKTOP-AB12CD` → `desktop-ab12cd`) |
| Target repositories | `--target OWNER/REPO` (repeat) | none: `check` refuses until there is one |
| Work folder (fresh clone per session; logs in `<it>/logs`) | `--work-root` | `~/afs-work` |
| Most sessions at once (also capped by the target's `concurrency.max_parallel_workers`) | `--max-parallel` | 3 |
| Seconds between polls | `--interval` | 60 |
| Lease minutes | `--lease-minutes` | 30 |
| Session time limit: minutes, or `unlimited` | `--session-minutes` | 120 |
| Sandbox: `copilot`, `distro`, `none` or `sbx` | `--sandbox` | `none` (ADR-0093) |

```bash
# interactive: asks for each setting
/tmp/afsw/afs-worker-*/afs-worker.sh install

# silent: what's given, defaults for the rest
/tmp/afsw/afs-worker-*/afs-worker.sh install --unattended \
  --worker-id wsl-vinny-1 --target martins-vds/ai-factory-synthetic-target

# later: change one setting, keep the rest
afs-worker configure --unattended --max-parallel 2
```

A bad value given as an option stops the install and says what to use. A bad answer at a prompt is asked again.
`update` reinstalls silently, so it keeps your settings. The worker never reads its config from a checkout.

To use another Python, set `AFS_WORKER_PYTHON=3.13` and rerun `afs-worker setup`; the venv is rebuilt when its
version differs.

## Run

| Command | What it does |
|---|---|
| `afs-worker check` | Preflight: config, sandbox prerequisites, CLIs, no shadowing `afs-*` agents, and each sign-in the worker needs, by name (`gh auth login`, `gh auth setup-git`, no classic PAT where Copilot CLI looks first). Claims nothing. |
| `afs-worker once` | Admit what fits once, then reconcile until those sessions end. Use it for drills. |
| `afs-worker run` | The controller loop in the foreground, until Ctrl-C. |
| `afs-worker start` | The controller loop in the background (log: `~/.afs-worker/worker.log`). It refuses if `check` fails. |
| `afs-worker stop` | Stops the loop only. Sessions keep running, and a `start` within `lease_minutes` adopts them, so an `update` loses no work. |
| `afs-worker stop --session HM-07` | Stops one session (by ticket, `owner/repo#7` or `#7`) and hands its ticket off. The loop and the other sessions carry on. |
| `afs-worker stop --sessions` | Also stops every session now and hands its ticket off. |
| `afs-worker drain` (waits until the loop exits; use a second terminal) | Claims nothing new; the loop exits once its sessions end (before a reboot, say). |
| `afs-worker status` | The loop and the sessions it holds (ticket, pid, lease, deadline, log). |
| `afs-worker clean [--days N] [--force]` | Remove session clones no held session uses, older than N days (default 7). A delivered session's clone is removed at delivery; a handed-off one stays for a look until `clean`. A clone holding work no remote has (commits no remote branch has after `git fetch --prune`, or uncommitted files other than the hooks' records) is kept and listed, since it may hold the only copy of the work, unless `--force`. Logs stay. |
| `afs-worker logs [SESSION]` | Follow a session's `session.log`, named as `stop --session` takes it (ticket, `owner/repo#7` or `#7`); for a ticket no longer held, its newest session. With no session: list the held sessions' logs, then follow the loop's own log, which only `start` writes. |
| `afs-worker update [X.Y.Z]` | Download a release (latest by default), verify its checksum, install it, and restart if it was running. |

Each session writes its own log to `~/afs-work/logs/<ticket>-<time>/`. That folder holds `session.log` (the
agent's output), Copilot's own logs (`--log-dir`), and `started.json` and `result.json`, which the controller reads.

### Unlimited sessions

`--session-minutes unlimited` (or `session_minutes: unlimited` in the config) removes the time limit. A session
then runs until it ends by itself, and its lease is renewed all that time. A session stuck without exiting then
holds its ticket until you end it (see "Stopping one session"). `afs-worker status` shows each session's start, and `deadline none`.

## Stopping one session

Two ways, and neither touches the other sessions:
- **From the machine:** `afs-worker stop --session HM-07`. It accepts the ticket, `owner/repo#7` or `#7`, as
  `afs-worker status` lists them. It stops that session's whole process tree right away and labels the ticket
  `afs:handoff`: the work needs a human's look.
- **From anywhere:** remove the `afs:worker:local` label from the issue, or close it. The next pass (within
  `interval` seconds) stops the session and releases the claim, with no handoff. That's a cancel.

The command and the loop lock each session record while acting on it, so they never act on the same session at
once.

## The agent command

The default uses only options in GitHub's Copilot CLI command reference:

```
copilot --sandbox --agent=<role> --allow-all-tools --no-ask-user --log-dir=<session logs> -p "<prompt>"
```

| Option | Why |
|---|---|
| `--sandbox` | Turns the OS-level sandbox on for this session, without changing the saved setting. |
| `--agent=<role>` | The custom agent the ticket declares (`**Role:** \`afs-…\``). It must exist as `.github/agents/<role>.agent.md` in the target, or the session hands off without running. |
| `--allow-all-tools` | Required for non-interactive mode. Acceptable here only because the sandbox bounds what tools can do. |
| `--no-ask-user` | The agent works without pausing to ask questions nobody will answer. |
| `--log-dir`, `-p` | The session's log folder, and the prompt: the issue body plus the delivery instructions. |

`agent_command` in the config can override it. Keep `{agent}`, `{log_dir}` and `{prompt}`.

## How it works: a controller loop (ADR-0081)

GitHub's labels are the **desired state**. The session records in `~/.afs-worker/sessions/` and their processes are
the **actual state**. Every `interval` seconds, one pass compares the two and acts on each difference. A pass
that fails partway is finished by the next one, and so is a worker that crashed.

1. **For each session it holds:**
   - **Issue closed, or `afs:worker:local` removed:** stop the session and release the claim. Removing the label
     is the way to cancel.
   - **Its lease label gone:** stop the session; `afs:handoff`.
   - **Running:** renew the lease each third of `lease_minutes`, for as long as it runs. Past `session_minutes`
     (unless it is `unlimited`), stop the session's whole
     process tree; `afs:handoff`.
   - **Ended:** check that the lease labels weren't touched and that exactly one PR came from `local/<ticket>`. If
     the agent pushed but opened no PR, open it. Then label `afs:delivered`, or `afs:handoff` if anything is
     off, the session handed off, or it ended without a result (killed, or the machine restarted).
2. **Releases** any lease of its own that has no session record.
3. **Admits** new tickets up to capacity. A ticket qualifies if it's labelled `afs:worker:local` without
   `afs:claimed`, `afs:delivered` or `afs:handoff`. Expired leases are cleared first. It claims with `afs:claimed`
   plus `afs:lease:<worker-id>:<expiry>`, and backs off if another worker's lease was labelled first. Sessions
   claimed in the same minute share a lease label's name, so the worker only ever takes a lease off its own
   issue; repository lease labels are deleted once expired. A handoff posts its reason on the issue.

Each session is its own process group. It clones the target into a fresh folder, checks out the ticket's base,
creates `local/<ticket>`, runs `afs-session-setup all` (ADR-0085) and then the agent in the sandbox, with the
setup's PATH and environment. If setup fails, the agent never starts and the ticket is handed off. When the agent
exits, or the session is stopped, the session takes its services down. A worker killed outright can leave an
`afs-*` compose project behind: `docker compose ls`, then `docker compose -p <name> down -v`.

**How a session reaches its services (ADR-0087).** Copilot CLI's sandbox reaches no TCP port on the machine
(loopback, WSL's address or a container's) and ends whatever a command starts when the command finishes. It
does reach a socket file in the session's folder. So setup runs a relay from `.afs-local/s/<service>-<port>.sock`
to each container, and `afs-run` listens on the profile's ports (`127.0.0.1:5432`) inside the sandbox while its
command runs. Agents run every command that needs a service through `afs-run`, as they do for gates anyway.

**Machine architecture.** RTK is pinned per architecture (ADR-0086), so a worker on ARM, such as WSL on
Windows on ARM, gets the ARM build. It isn't a child that dies with the worker. A restarted
worker finds it by its record (pid and start time) and keeps supervising it.

## Releasing (maintainers)

Push a tag `afs-worker-vX.Y.Z` on the harness. The `afs-worker release` workflow runs the worker's tests, builds
the archive with `tools/package_worker.py` (reproducible), and publishes it with its `.sha256`.
