#!/usr/bin/env bash
# install-afs-worker.sh: download an afs-worker release, verify it, install it, and put it on the PATH.
#
#   curl -LsSf https://raw.githubusercontent.com/martins-vds/ai-factory-swarm/main/tools/install-afs-worker.sh \
#     | bash -s -- [--tag TAG] [--dir DIR] [--repo OWNER/REPO] [--no-path] [SETTINGS...]
#
# It checks the archive against the release's SHA-256 before installing anything, installs into DIR, keeps one
# marked block in ~/.bashrc that adds DIR/bin to the PATH and exports AFS_WORKER_HOME=DIR (replaced, not duplicated,
# when you reinstall elsewhere), then runs `afs-worker check`. Works with every release, 0.1.0 included.
# Downloads with curl (the repository is public), falling back to gh for a private --repo. Setup's questions read
# your terminal, even when this script arrives through a pipe; with no terminal, setup takes the defaults.
# Running it again upgrades in place and keeps your settings.
#
# Everything runs from main, called on the last line: piped into bash, the script is read whole before any command
# can read stdin and swallow the rest of it.
set -euo pipefail

usage() {
  cat <<'EOF'
install-afs-worker.sh: download an afs-worker release, verify it, install it, and put it on the PATH.

  curl -LsSf https://raw.githubusercontent.com/martins-vds/ai-factory-swarm/main/tools/install-afs-worker.sh \
    | bash -s -- [--tag TAG] [--dir DIR] [--repo OWNER/REPO] [--no-path] [SETTINGS...]

  --tag TAG     afs-worker-vX.Y.Z, vX.Y.Z or X.Y.Z (default: the latest afs-worker release)
  --dir DIR     where the worker lives: releases, venv, config and bin/ (default: ~/.afs-worker)
  --repo REPO   the harness repository (default: martins-vds/ai-factory-swarm)
  --no-path     don't touch ~/.bashrc
  SETTINGS      passed to the worker's setup: --worker-id ID, --target OWNER/REPO (repeatable), --work-root,
                --max-parallel, --interval, --lease-minutes, --session-minutes, --sandbox,
                --unattended | --interactive
EOF
}

die() { echo "install-afs-worker: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 isn't on the PATH. $2"; }
have() { command -v "$1" >/dev/null 2>&1; }

latest_tag() {  # the newest afs-worker-v* release; the API lists releases newest first
  local repo="$1" tag=""
  tag="$(curl -fsSL "https://api.github.com/repos/$repo/releases?per_page=100" 2>/dev/null \
    | grep -o '"tag_name": *"afs-worker-v[0-9][0-9.]*"' | head -n 1 | sed 's/.*"\(afs-worker-v[^"]*\)"/\1/')" || true
  if [[ -z "$tag" ]] && have gh; then
    tag="$(gh release list --repo "$repo" --limit 100 --json tagName --jq \
      '[.[].tagName | select(startswith("afs-worker-v"))][0] // empty')" || true
  fi
  echo "$tag"
}

download() {  # download REPO TAG FILE...: each release file into the current folder
  local repo="$1" tag="$2"; shift 2
  local f ok=1
  for f in "$@"; do
    curl -fsSL -o "$f" "https://github.com/$repo/releases/download/$tag/$f" 2>/dev/null || { ok=""; break; }
  done
  [[ -n "$ok" ]] && return 0
  have gh || return 1
  for f in "$@"; do gh release download "$tag" --repo "$repo" --pattern "$f" --clobber || return 1; done
}

main() {
  local repo="martins-vds/ai-factory-swarm" tag="" dir="$HOME/.afs-worker" edit_path=1
  local settings=()
  local begin="# >>> afs-worker >>>" end="# <<< afs-worker <<<"
  while (($#)); do
    case "$1" in
      --tag) [[ $# -ge 2 ]] || die "--tag needs a value"; tag="$2"; shift 2 ;;
      --tag=*) tag="${1#*=}"; shift ;;
      --dir) [[ $# -ge 2 ]] || die "--dir needs a folder"; dir="$2"; shift 2 ;;
      --dir=*) dir="${1#*=}"; shift ;;
      --repo) [[ $# -ge 2 ]] || die "--repo needs OWNER/REPO"; repo="$2"; shift 2 ;;
      --repo=*) repo="${1#*=}"; shift ;;
      --no-path) edit_path=""; shift ;;
      -h|--help) usage; return 0 ;;
      *) settings+=("$1"); shift ;;
    esac
  done
  need curl ""
  need tar ""
  need sha256sum ""

  if [[ -z "$tag" ]]; then
    tag="$(latest_tag "$repo")"
    [[ -n "$tag" ]] || die "no afs-worker release found in $repo"
  fi
  local version="${tag#afs-worker-}"
  version="${version#v}"
  tag="afs-worker-v$version"
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "tag '$tag' isn't afs-worker-vX.Y.Z"

  mkdir -p "$dir"
  dir="$(cd "$dir" && pwd)"
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT

  echo "Downloading $tag from $repo"
  local archive="afs-worker-$version.tar.gz"
  (cd "$tmp" && download "$repo" "$tag" "$archive" "$archive.sha256") || die "couldn't download $tag from $repo"
  (cd "$tmp" && sha256sum -c "$archive.sha256") || die "checksum mismatch for $tag; nothing installed"
  tar -xzf "$tmp/$archive" -C "$tmp"

  # Setup's questions need a terminal. Piped in, stdin is this script, so they read the terminal itself; with no
  # terminal (CI, cron), setup takes the defaults.
  local input=/dev/null
  if (exec </dev/tty) 2>/dev/null; then input=/dev/tty; fi
  AFS_WORKER_HOME="$dir" "$tmp/afs-worker-$version/afs-worker.sh" install "${settings[@]}" <"$input"
  # Releases before 0.1.1 linked ~/.local/bin and found their folder only through AFS_WORKER_HOME: link the command
  # here for every release, and export the folder in the PATH block below.
  mkdir -p "$dir/bin"
  ln -sfn "$dir/current/afs-worker.sh" "$dir/bin/afs-worker"

  if [[ -n "$edit_path" ]]; then
    local rc="$HOME/.bashrc"
    touch "$rc"
    # One block, always for the folder just installed: drop any earlier block, then append.
    awk -v b="$begin" -v e="$end" '$0 == b {skip = 1; next} $0 == e {skip = 0; next} !skip' "$rc" > "$tmp/bashrc"
    printf '%s\nexport AFS_WORKER_HOME="%s"\nexport PATH="%s/bin:$PATH"\n%s\n' "$begin" "$dir" "$dir" "$end" \
      >> "$tmp/bashrc"
    cat "$tmp/bashrc" > "$rc"
    echo "added $dir/bin to the PATH in $rc (open a new shell, or: source ~/.bashrc)"
  fi

  echo
  if AFS_WORKER_HOME="$dir" "$dir/bin/afs-worker" check </dev/null; then
    echo "afs-worker is ready: afs-worker once (one poll) or afs-worker start (in the background)"
  else
    echo "Fix what check reported, then run: afs-worker check   (settings: afs-worker configure)"
  fi
}

main "$@"
