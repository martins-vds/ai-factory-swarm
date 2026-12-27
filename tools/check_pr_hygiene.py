#!/usr/bin/env python3
"""Three PR checks that were shell in the harness-check workflow, so a session can run them too (ADR-0096).

  check_pr_hygiene.py session-records --base origin/main   session records are append-only (ADR-0021)
  check_pr_hygiene.py quirk-drafts [--base origin/B --default main]   no quirk draft is left unopened
  check_pr_hygiene.py rtk-block [--rtk PATH]               the RTK block and hook are what the pinned RTK writes (ADR-0015)

rtk-block runs `rtk init --copilot` in a scratch copy of the two files, never in the checkout, and compares.
"""
import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

CI = "GITHUB_ACTIONS" in os.environ
RTK_FILES = (".github/copilot-instructions.md", ".github/hooks/rtk-rewrite.json")


def error(msg, file=None):
    if CI:
        print(f"::error{' file=' + file if file else ''}::{msg}")
    else:
        print(f"{file + ': ' if file else ''}{msg}", file=sys.stderr)


def session_records(base):
    """ADR-0021: a PR may add session records, never change or delete one. The daily report and billing files
    under .migration/costs/ are rewritten by the costs workflow, so only the top-level records count."""
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=DMR", f"{base}...HEAD", "--",
                          ".migration/costs/"], capture_output=True, text=True)
    if out.returncode:
        error(f"can't diff against {base}: {out.stderr.strip()}")
        return 1
    changed = [f for f in out.stdout.split() if re.fullmatch(r"\.migration/costs/[^/]+\.json", f)]
    for f in changed:
        error("A session record was changed or deleted; records are append-only (ADR-0021)", f)
    print(f"AFS-RESULT check=session-records changed={len(changed)}")
    return 1 if changed else 0


def quirk_drafts(base=None, default=None):
    """Quirk drafts are an outbox: the orchestrator opens each as an issue and removes the file.

    A PR into another PR's branch (a recording, a Verifier, a continuation) fails only on drafts it adds itself: it
    inherits its base's drafts, which are opened later on the PR into the default branch, where every draft is
    checked. M7 (adopt#36): a recording PR into the Characterizer's branch couldn't merge because that branch had a
    quirk draft, which is normally opened after the replay cases, which need the recording."""
    drafts = sorted(str(p) for p in pathlib.Path(".migration/quirks").glob("*.md"))
    branch = (base or "").removeprefix("origin/")
    if base and default and branch != default:
        out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=A", f"{base}...HEAD", "--",
                              ".migration/quirks/"], capture_output=True, text=True)
        if out.returncode == 0:
            added = set(out.stdout.split())
            inherited = [d for d in drafts if d not in added]
            if inherited:
                print(f"inherited from `{branch}`, checked on the PR into `{default}`: {', '.join(inherited)}")
            drafts = [d for d in drafts if d in added]
    for f in drafts:
        error(f"Quirk draft not yet opened as an issue: {f} (the orchestrator runs afs-quirk-open, which opens it, "
              "links it in the ledger and removes the draft)", f)
    print(f"AFS-RESULT check=quirk-drafts drafts={len(drafts)}")
    return 1 if drafts else 0


def rtk_block(rtk):
    exe = rtk or shutil.which("rtk")
    if not exe:
        error("rtk isn't on the PATH (afs-session-setup's `rtk` step installs the pinned one)")
        return 2
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        for f in RTK_FILES:
            if pathlib.Path(f).is_file():
                (d / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, d / f)
        r = subprocess.run([exe, "init", "--copilot"], cwd=d, capture_output=True, text=True)
        if r.returncode:
            error(f"`rtk init --copilot` exited {r.returncode}: {r.stderr.strip()[-400:]}")
            return 1
        bad = []
        for f in RTK_FILES:
            have = pathlib.Path(f).read_bytes() if pathlib.Path(f).is_file() else None
            want = (d / f).read_bytes() if (d / f).is_file() else None
            if have != want:
                bad.append(f)
        extra = [p.relative_to(d).as_posix() for p in (d / ".github").rglob("*")
                 if p.is_file() and p.relative_to(d).as_posix() not in RTK_FILES
                 and not pathlib.Path(p.relative_to(d)).is_file()]
    for f in bad:
        error("differs from what the pinned RTK writes; restore it (`rtk init --copilot`), don't edit it", f)
    for f in extra:
        error("the pinned RTK writes this file and it is missing", f)
    print(f"AFS-RESULT check=rtk-block differing={len(bad) + len(extra)}")
    return 1 if bad or extra else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="check", required=True)
    s = sub.add_parser("session-records")
    s.add_argument("--base", required=True)
    q = sub.add_parser("quirk-drafts")
    q.add_argument("--base", help="the PR's base, e.g. origin/<base ref>")
    q.add_argument("--default", help="the default branch; a PR into another branch checks only drafts it adds")
    r = sub.add_parser("rtk-block")
    r.add_argument("--rtk")
    a = ap.parse_args(argv)
    if a.check == "session-records":
        return session_records(a.base)
    if a.check == "quirk-drafts":
        return quirk_drafts(a.base, a.default)
    return rtk_block(a.rtk)


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
