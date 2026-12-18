# Local workers (ADR-0080)

A local worker runs on your own machine (for example WSL). It picks up tickets labelled `afs:worker:local` and
runs each one in Copilot CLI's local sandbox. It lives only in this harness repository (`tools/afs-worker`), not
in any target. One worker serves several targets, so it never depends on a target's checkout.

## Install (once per machine)

On Ubuntu under WSL:

```bash
# 1. Tools the worker calls
sudo apt install -y git python3 python3-yaml bubblewrap slirp4netns uidmap iptables
#    Copilot CLI's sandbox on Linux needs bubblewrap 0.5+, slirp4netns, util-linux unshare/nsenter 2.35+,
#    iptables and /dev/net/tun. Check: bwrap --version; slirp4netns --version; ls /dev/net/tun

# 2. GitHub CLI, signed in as the account the worker acts for (for now, the operator)
#    https://cli.github.com, then:
gh auth login

# 3. Copilot CLI, signed in
npm install -g @github/copilot     # needs Node.js 22+
copilot                             # sign in once with /login, then leave

# 4. The harness: a checkout of this repository, pinned to a release
git clone https://github.com/martins-vds/ai-factory-swarm ~/afs-harness
```

### Copilot's sandbox settings (once, interactively)

Sandbox settings are per user and per machine; Copilot doesn't read them from a repository. Start `copilot`
once and run:
- `/sandbox enable`: sandboxing on for every session, headless ones included.
- `/sandbox config`, then:
  - **Credentials:** keep **Authenticate git** and **Authenticate gh** on. The agent pushes and opens its PR
    through the credential proxy, and never sees the token.
  - **Network:** keep **Allow outbound connections** on. If you add any Allow rule, include `github.com` and
    `api.github.com`.
  - Turn **Allow sandbox bypass** off. With nobody there to approve, a blocked command must fail, not wait.
- `/sandbox status`: confirm it says enabled.

## Configure

`~/.afs-worker/config.yaml` (the worker never reads its config from a checkout):

```yaml
worker_id: wsl-vinny-1            # [a-z0-9-], at most 20 characters: appears in lease labels
targets: [martins-vds/ai-factory-synthetic-target]
work_root: ~/afs-work             # each session gets a fresh clone here
interval: 60
max_parallel: 3                   # also capped by each target's concurrency.max_parallel_workers
lease_minutes: 30
session_minutes: 120
sandbox: copilot
agent_command: [copilot, --sandbox, --agent, "{agent}", --allow-all-tools, -p, "{prompt}"]
```

`{agent}` is the role the ticket declares (`**Role:** \`afs-…\``), resolved from the target's
`.github/agents/`. `{prompt}` is the issue body plus the delivery instructions.

## Run

```bash
cd ~/afs-harness
python3 tools/afs-worker check       # preflight: sandbox prerequisites, CLIs, config. Claims nothing.
python3 tools/afs-worker once        # one poll: claim what fits, run those sessions, wait for them, exit
python3 tools/afs-worker run         # poll every `interval` seconds until stopped
```

`run` is a long-lived process. Without a service manager, keep it in `tmux` (or
`nohup python3 tools/afs-worker run >> ~/afs-work/worker.log 2>&1 &`). Stopping it mid-session leaves the
lease to lapse, and the ticket becomes free again after `lease_minutes`.

## What it does with a ticket

1. **Lists** open issues labelled `afs:worker:local` without `afs:claimed`, `afs:delivered` or `afs:handoff`, and
   clears any lease past its expiry.
2. **Claims** with `afs:claimed` plus `afs:lease:<worker-id>:<expiry>`. If another worker's lease was labelled
   first, it backs off.
3. **Clones** the target into a fresh directory, checks out the ticket's base branch, and creates
   `local/<ticket>`.
4. **Runs** the agent in the sandbox, headless, and renews the lease every third of `lease_minutes`.
5. **Checks and relabels.** It checks that the lease labels weren't touched and that exactly one PR came from the
   branch. It opens the PR itself if the agent pushed but opened none, then labels the issue `afs:delivered`, or
   `afs:handoff` if anything is off or the session handed off.
