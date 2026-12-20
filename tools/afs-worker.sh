#!/usr/bin/env bash
# afs-worker.sh: install, set up, run and update the AFS local worker (ADR-0080, docs/local-workers.md).
#
# Ships in the afs-worker release archive next to the worker. The worker runs in its own uv virtual
# environment with a pinned Python, so nothing depends on the Python installed on the machine.
#
#   ./afs-worker.sh install [SETTINGS]  from an extracted release: copy it under $AFS_WORKER_HOME, link
#                                    $AFS_WORKER_HOME/bin/afs-worker, then set up (install-afs-worker.sh does all
#                                    of this from a tag, and puts that bin folder on the PATH)
#   afs-worker setup [SETTINGS]      uv: install the pinned Python, (re)create the venv, install requirements;
#                                    then configure
#   afs-worker configure [SETTINGS]  write the config: every setting, given, asked for or defaulted
#     SETTINGS: --worker-id ID --target OWNER/REPO (repeatable) --work-root DIR --max-parallel N --interval SEC
#               --lease-minutes N --session-minutes N|unlimited --sandbox copilot|distro|none|sbx, and --unattended | --interactive.
#     A setting not given is asked for when stdin is a terminal (Enter keeps the value in brackets: the
#     configured one, else the default). Unattended, it keeps the configured value or takes the default.
#     The default worker id is this machine's hostname, made valid.
#   afs-worker check                 preflight only; claims nothing
#   afs-worker once                  one poll: claim what fits, run those sessions, wait, exit
#   afs-worker run                   poll in the foreground until Ctrl-C
#   afs-worker start                 the controller loop in the background (log: ~/.afs-worker/worker.log)
#   afs-worker stop [--sessions]     stop the loop; sessions keep running and a start within lease_minutes
#                                    adopts them. --sessions also stops every session and hands its ticket off
#   afs-worker stop --session S      stop one session (ticket HM-07, owner/repo#7 or #7) and hand it off;
#                                    the loop and the other sessions carry on
#   afs-worker drain                 claim nothing new; waits until the loop exits once its sessions end
#   afs-worker status                the loop and the sessions it holds
#   afs-worker clean [--days N] [--force]  remove clones no session holds, older than N days (default 7);
#                                    keeps clones with unpushed or uncommitted work unless --force
#   afs-worker logs [SESSION]        follow a session's log (ticket, owner/repo#7 or #7), or the loop's
#   afs-worker update [VERSION]      download a release (latest by default), verify its checksum, install it
#   afs-worker version
#
# Environment: AFS_WORKER_HOME (~/.afs-worker), AFS_WORKER_CONFIG ($AFS_WORKER_HOME/config.yaml),
# AFS_WORKER_PYTHON (3.12, the harness CI's version), AFS_WORKER_REPO (martins-vds/ai-factory-swarm).
set -euo pipefail

PY_VERSION="${AFS_WORKER_PYTHON:-3.12}"
REPO="${AFS_WORKER_REPO:-martins-vds/ai-factory-swarm}"
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# An installed copy lives in <home>/releases/<version>: it finds its home from there, so a custom install
# folder needs no environment variable. An extracted archive uses AFS_WORKER_HOME, else ~/.afs-worker.
if [[ -n "${AFS_WORKER_HOME:-}" ]]; then
  AFS_HOME="$AFS_WORKER_HOME"
elif [[ "$(basename "$(dirname "$HERE")")" == releases && -f "$HERE/VERSION" ]]; then
  AFS_HOME="$(cd "$HERE/../.." && pwd)"
else
  AFS_HOME="$HOME/.afs-worker"
fi
CONFIG="${AFS_WORKER_CONFIG:-$AFS_HOME/config.yaml}"
VENV="$AFS_HOME/venv"
PIDFILE="$AFS_HOME/worker.pid"
LOGFILE="$AFS_HOME/worker.log"
STATE="$(dirname "$CONFIG")/sessions"
FILES=(afs-worker afs_trace.py afs-worker.sh requirements.txt VERSION README.md)

die() { echo "afs-worker: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 isn't on the PATH. $2"; }
version() { cat "$HERE/VERSION" 2>/dev/null || echo "dev"; }

running() {
  [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

cmd_install() {
  local v dest
  local opts=("$@")
  v="$(version)"
  [[ "$v" != dev ]] || die "install runs from an extracted release archive (it has a VERSION file)"
  dest="$AFS_HOME/releases/$v"
  mkdir -p "$dest" "$AFS_HOME/bin"
  if [[ "$HERE" != "$dest" ]]; then
    for f in "${FILES[@]}"; do cp "$HERE/$f" "$dest/$f"; done
  fi
  chmod +x "$dest/afs-worker" "$dest/afs-worker.sh"
  ln -sfn "$dest" "$AFS_HOME/current"
  ln -sfn "$AFS_HOME/current/afs-worker.sh" "$AFS_HOME/bin/afs-worker"
  echo "afs-worker $v installed in $dest; command: $AFS_HOME/bin/afs-worker"
  case ":$PATH:" in *":$AFS_HOME/bin:"*) ;; *) echo "note: $AFS_HOME/bin isn't on your PATH yet";; esac
  "$dest/afs-worker.sh" setup "${opts[@]}"
}

cmd_setup() {
  need uv "Install it: https://docs.astral.sh/uv/getting-started/installation/"
  mkdir -p "$AFS_HOME"
  uv python install "$PY_VERSION"
  local have=""
  [[ -x "$VENV/bin/python" ]] && have="$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  if [[ "$have" != "$PY_VERSION" ]]; then
    uv venv --clear --python "$PY_VERSION" "$VENV"
  fi
  uv pip install --python "$VENV/bin/python" -r "$HERE/requirements.txt"
  echo "venv: $VENV (Python $("$VENV/bin/python" -V | cut -d' ' -f2))"
  "$VENV/bin/python" "$HERE/afs-worker" configure --config "$CONFIG" "$@"
  echo "config: $CONFIG; next: afs-worker check"
}

py() {
  [[ -x "$VENV/bin/python" ]] || die "no virtual environment at $VENV; run: afs-worker setup"
  AFS_WORKER_LOG="$LOGFILE" "$VENV/bin/python" "$HERE/afs-worker" "$@" --config "$CONFIG"
}

worker() {
  [[ -x "$VENV/bin/python" ]] || die "no virtual environment at $VENV; run: afs-worker setup"
  local cmd="$1"; shift
  exec "$VENV/bin/python" "$HERE/afs-worker" "$cmd" --config "$CONFIG" "$@"
}

cmd_start() {
  running && die "already running (pid $(cat "$PIDFILE"))"
  [[ -x "$VENV/bin/python" ]] || die "no virtual environment at $VENV; run: afs-worker setup"
  "$VENV/bin/python" "$HERE/afs-worker" check --config "$CONFIG" || die "preflight failed; not starting"
  rm -f "$STATE/draining"
  # Sessions run in process groups of their own, so they outlive this loop; a restart adopts them.
  setsid nohup "$VENV/bin/python" "$HERE/afs-worker" run --config "$CONFIG" >>"$LOGFILE" 2>&1 < /dev/null &
  echo $! > "$PIDFILE"
  echo "started (pid $!); log: $LOGFILE"
}

cmd_stop() {
  local sessions=""
  if [[ "${1:-}" == --session ]]; then
    [[ -n "${2:-}" ]] || die "--session needs a ticket, owner/repo#N or #N (see: afs-worker status)"
    py abort "$2"
    return
  fi
  [[ "${1:-}" == --session=* ]] && { py abort "${1#*=}"; return; }
  [[ -z "${1:-}" || "$1" == --sessions ]] || die "unknown option '$1'; see: afs-worker help"
  [[ "${1:-}" == --sessions ]] && sessions=1
  if running; then
    local pid; pid="$(cat "$PIDFILE")"
    kill -TERM "$pid"
    for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null || true
    echo "stopped the loop"
  else
    echo "the loop isn't running"
  fi
  rm -f "$PIDFILE"
  if [[ -n "$sessions" ]]; then
    py abort
    echo "stopped every session and handed its ticket off"
  else
    echo "sessions keep running; afs-worker start within lease_minutes adopts them (stop --sessions ends them)"
  fi
}

cmd_drain() {
  py drain
  running || { echo "the loop isn't running"; return 0; }
  local pid; pid="$(cat "$PIDFILE")"
  while kill -0 "$pid" 2>/dev/null; do sleep 15; done
  rm -f "$PIDFILE"
  echo "drained and stopped"
}

cmd_status() {
  echo "version: $(version) ($HERE)"
  echo "config:  $CONFIG"
  echo "venv:    $VENV"
  if running; then echo "worker:  running (pid $(cat "$PIDFILE"))"; else echo "worker:  stopped"; fi
  [[ -x "$VENV/bin/python" ]] && py status
  return 0
}

cmd_logs() {
  # logs SESSION: follow that session's log (a ticket, owner/repo#7 or #7, as stop --session takes);
  # logs: follow the loop's log, after listing the sessions it holds, since `once` doesn't write the loop log
  if [[ $# -gt 0 ]]; then
    local log; log="$(py session-log "$1")" || exit 1
    echo "following $log" >&2
    exec tail -n 100 -F "$log"
  fi
  local held; held="$(py session-log 2>/dev/null || true)"
  if [[ -n "$held" ]]; then
    echo "sessions (follow one with: afs-worker logs <ticket>):" >&2
    while IFS= read -r line; do echo "  $line"; done <<<"$held" >&2
  fi
  touch "$LOGFILE"; echo "following the worker loop's log: $LOGFILE" >&2
  exec tail -n 100 -f "$LOGFILE"
}

cmd_update() {
  need gh "Install the GitHub CLI and run: gh auth login"
  local tag tmp was_running=""
  if [[ $# -gt 0 ]]; then
    local v="${1#afs-worker-}"; tag="afs-worker-v${v#v}"      # 0.3.11, v0.3.11 or afs-worker-v0.3.11
  else
    tag="$(gh release list --repo "$REPO" --limit 100 --json tagName --jq \
      '[.[].tagName | select(startswith("afs-worker-v"))][0] // empty')"
    [[ -n "$tag" ]] || die "no afs-worker release in $REPO"
  fi
  tmp="$(mktemp -d)"; trap "rm -rf '$tmp'" EXIT   # expanded now: at exit the local is gone (set -u)
  gh release download "$tag" --repo "$REPO" --dir "$tmp" --pattern 'afs-worker-*.tar.gz*' \
    || die "release $tag not found in $REPO; nothing installed"
  (cd "$tmp" && sha256sum -c ./*.sha256) || die "checksum mismatch for $tag; nothing installed"
  tar -xzf "$tmp"/afs-worker-*.tar.gz -C "$tmp"
  running && { was_running=1; cmd_stop; }
  AFS_WORKER_HOME="$AFS_HOME" "$tmp"/afs-worker-*/afs-worker.sh install --unattended
  [[ -n "$was_running" ]] && "$AFS_HOME/current/afs-worker.sh" start
  return 0
}

case "${1:-help}" in
  install) shift; cmd_install "$@" ;;
  setup) shift; cmd_setup "$@" ;;
  configure) shift; worker configure "$@" ;;
  check|once|run) worker "$@" ;;
  start) cmd_start ;;
  stop) shift; cmd_stop "$@" ;;
  drain) cmd_drain ;;
  clean) shift; py clean "$@" ;;
  status) cmd_status ;;
  logs) shift; cmd_logs "$@" ;;
  update) shift; cmd_update "$@" ;;
  version) version ;;
  help|-h|--help) sed -n '2,35p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' ;;
  *) die "unknown command '$1'; see: afs-worker help" ;;
esac
