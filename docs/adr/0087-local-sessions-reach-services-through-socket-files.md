# ADR-0087: Local sessions reach their test services through socket files

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: probes in a real Copilot CLI sandbox on the operator's machine (afs-debug#1, 2026-12-19); supersedes
  ADR-0085 decision 4's "container address"

## Context
ADR-0085 had local sessions reach their test services at the containers' addresses, on the strength of an early
probe that a sandboxed session reached a server on WSL's address with "Allow local network" on. Seven probes
in Copilot CLI 1.0.129's sandbox, WSL on ARM, NAT networking, "Allow local network" on, showed otherwise:

1. Raw TCP from the sandbox to a container's address (172.17.0.3:5432) times out; from the host it connects.
2. Raw TCP to WSL's own address times out too, for a plain Python server on 8765 and on 32768 and for a
   Docker-published database. The early probe most likely went through Copilot's web fetch, which runs
   outside the sandbox.
3. A background process started by one sandboxed command, even under `nohup setsid`, is gone before the next
   command. Loopback HTTP goes through the sandbox's proxy.
4. A Unix socket file in the command's folder is reachable.
5. Within one sandboxed command, raw TCP to a listener on `127.0.0.1` in the same command works, and that
   listener can relay through a socket file to a server outside the sandbox.

## Decision
1. **Outside the sandbox, a relay.** `afs-session-setup services --isolate` serves each published port of each
   test service as `.afs-local/s/<service>-<container port>.sock`, forwarding to the container's address.
   - It runs as one process in the session's process group, so a stop that signals the group ends it.
     `down` ends it otherwise and removes the sockets.
   - Socket paths longer than `sun_path` allows are reached through `/proc/self/fd/<dir>/<name>`.
2. **Inside the sandbox, `afs-run` listens** on each mapped `127.0.0.1:<published port>` while its command runs,
   and passes connections through the socket.
   - `AFS_SERVICES_SOCKETS` (`host:port=path ...`) carries the mapping.
   - A port an outer `afs-run` already holds is skipped.
3. `services.env` stays exactly as the profile wrote it: the target's tests and the legacy app connect to
   `127.0.0.1:5432` as they do in CI.
4. `afs-services check` reads the sockets in such a session. A relay closes a connection at once when its
   service is down, so a check fails on a down service, not just on a missing socket.
5. `afs-setup-check` tells agents that in a local session a command reaches the services only through
   `afs-run`, and not to run `afs-services up` there.

## Consequences
- No TCP port is opened on the machine or WSL's network for a session; parallel sessions have their own
  sockets and projects.
- "Allow local network" isn't needed.
- A service is reachable only inside `afs-run` commands. Agents already run gates, tests and characterization
  through it; a plain shell command that needs the database finds nothing listening.
- Two `afs-run` commands at once in one session share the ports: the second skips binding and is served by
  the first while it runs, and finds nothing once the first ends.
- ADR-0085's container-address rewriting and its refusal of a shared loopback host are gone. Each published
  port has its own socket.
