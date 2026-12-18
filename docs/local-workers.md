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

# Copilot CLI, signed in once
npm install -g @github/copilot
copilot                                  # /login, then /exit
```

### Copilot's sandbox settings (once, interactively)

These settings are per user and per machine (the `sandbox` key of `~/.copilot/settings.json`). The worker passes
`--sandbox` on every session anyway, so a session is sandboxed whatever the saved setting. Start `copilot` and
run `/sandbox config`:
- **Credentials:** keep git and `gh` authentication on. The agent pushes and opens its PR through the credential
  proxy, and never sees the token.
- **Network:** keep outbound connections allowed. If you add an allow-list, include `github.com` and
  `api.github.com`.
- **Bypass:** turn **Allow sandbox bypass** off. Bypass requests are on by default, and an approved bypass skips
  credential masking. With nobody there to approve, a blocked command must fail, not wait.

Then `/sandbox status` shows the result.

Don't keep an `afs-*` custom agent in `~/.copilot/agents`. Copilot CLI uses a user-level agent over the target's
one of the same name, so the worker refuses to start while one is there.

## Install

```bash
gh release download --repo martins-vds/ai-factory-swarm --pattern 'afs-worker-*.tar.gz*' --dir /tmp/afsw \
  "$(gh release list --repo martins-vds/ai-factory-swarm --json tagName \
     --jq '[.[].tagName | select(startswith("afs-worker-v"))][0]')"
(cd /tmp/afsw && sha256sum -c ./*.sha256) && tar -xzf /tmp/afsw/afs-worker-*.tar.gz -C /tmp/afsw
/tmp/afsw/afs-worker-*/afs-worker.sh install
```

`install` does the following:
- copies the release to `~/.afs-worker/releases/<version>` and points `~/.afs-worker/current` at it;
- links `~/.local/bin/afs-worker`;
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
| Session time limit, minutes | `--session-minutes` | 120 |
| Sandbox: `copilot` or `sbx` | `--sandbox` | `copilot` |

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
| `afs-worker check` | Preflight: config, sandbox prerequisites, CLIs, no shadowing `afs-*` agents. Claims nothing. |
| `afs-worker once` | One poll: claim what fits, run those sessions, wait for them, exit. Use it for drills. |
| `afs-worker run` | Poll every `interval` seconds in the foreground until Ctrl-C. |
| `afs-worker start` / `stop` | The same loop in the background (log: `~/.afs-worker/worker.log`). `start` refuses if `check` fails. `stop` also ends its running sessions; their leases lapse and the tickets free up after `lease_minutes`. |
| `afs-worker status` / `logs` | Whether it's running, which version, which config; follow the log. |
| `afs-worker update [X.Y.Z]` | Download a release (latest by default), verify its checksum, install it, and restart if it was running. |

Each session writes its own log to `~/afs-work/logs/<ticket>-<time>/`. That folder holds `session.log` (the
agent's output) and Copilot's own logs (`--log-dir`).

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

## What it does with a ticket

1. **Lists** open issues labelled `afs:worker:local` without `afs:claimed`, `afs:delivered` or `afs:handoff`, and
   clears any lease past its expiry.
2. **Claims** with `afs:claimed` plus `afs:lease:<worker-id>:<expiry>`. If another worker's lease was labelled
   first, it backs off.
3. **Clones** the target into a fresh folder, checks out the ticket's base branch, and creates `local/<ticket>`.
4. **Runs** the agent in the sandbox, headless, and renews the lease every third of `lease_minutes`.
5. **Checks and relabels.** It checks that the lease labels weren't touched and that exactly one PR came from the
   branch. It opens the PR itself if the agent pushed but opened none, then labels the issue `afs:delivered`, or
   `afs:handoff` if anything is off or the session handed off.

## Releasing (maintainers)

Push a tag `afs-worker-vX.Y.Z` on the harness. The `afs-worker release` workflow runs the worker's tests, builds
the archive with `tools/package_worker.py` (reproducible), and publishes it with its `.sha256`.
