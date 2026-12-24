#!/usr/bin/env python3
"""Check that the runtimes on PATH are the versions the profile's target stacks declare (ADR-0018).

Reads `target.stacks.*` from the profile and checks each entry that names a runtime with a version:

  python-3.13   → `python --version`     is 3.13.x
  node-22       → `node --version`       is 22.x
  java-21       → `java -version`        is 21.x
  dotnet-11     → `dotnet --list-sdks`   has an 11.x SDK (SDKs install side by side)

The runtimes are a table (RUNTIMES): a new language is one entry (ADR-0100). A source runtime that only runs on
Windows (.NET Framework) isn't in it: the legacy app is recorded on Windows, and its exchanges replayed here.

Other stack entries (frameworks, databases) are ignored: the compose services pin those.
Exit 1 with one line per mismatch or missing runtime. Bootstrap writes the same Python version into
the Copilot setup steps and CI, so a mismatch here means the environment drifted from the profile.

Usage: check_runtime.py [--profile .migration/profile.yaml]
"""
import argparse
import pathlib
import re
import shutil
import subprocess
import sys

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

RUNTIMES = {   # name: (command, pattern; every match is an installed version)
    "python": (["python", "--version"], r"Python (\d+(?:\.\d+)*)"),
    "node": (["node", "--version"], r"v(\d+(?:\.\d+)*)"),
    "java": (["java", "-version"], r'version "(?:1\.)?(\d+(?:\.\d+)*)'),
    "dotnet": (["dotnet", "--list-sdks"], r"(?m)^(\d+\.\d+\.\d+)\S*\s+\["),
}
STACK = re.compile(rf"^({'|'.join(RUNTIMES)})-(\d+(?:\.\d+)?)$")


def declared(profile):
    """[(runtime, version)] from target.stacks, e.g. [("python", "3.13")]."""
    stacks = ((profile.get("target") or {}).get("stacks") or {})
    out = []
    for entries in stacks.values():
        for entry in entries or []:
            m = STACK.match(str(entry).strip().lower())
            if m:
                out.append((m.group(1), m.group(2)))
    return out


def checked(profile):
    """[(runtime, version, side)]: the target's runtimes, then the source's for runtimes the target doesn't
    declare. The source's run the legacy app (characterization, slice acceptance), so they must be right too;
    where both declare one, only the target's can be on the PATH."""
    target = declared(profile)
    names = {rt for rt, _ in target}
    source = [(rt, v) for rt, v in runtimes_in(((profile.get("source") or {}).get("stacks")) or [])
              if rt not in names]
    return [(rt, v, "target") for rt, v in target] + [(rt, v, "source") for rt, v in source]


def runtimes_in(entries):
    out = []
    for entry in entries if isinstance(entries, list) else [e for v in entries.values() for e in (v or [])]:
        m = STACK.match(str(entry).strip().lower())
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def python_version(profile, default="3.12"):
    """The Python version bootstrap writes into the generated workflows."""
    return next((v for rt, v in declared(profile) if rt == "python"), default)


def installed(runtime):
    """Every version of the runtime the PATH offers: one for most, each SDK for dotnet."""
    cmd, pattern = RUNTIMES[runtime]
    if shutil.which(cmd[0]) is None:
        return []
    r = subprocess.run(cmd, capture_output=True, text=True)
    return re.findall(pattern, r.stdout + r.stderr)


def actual(runtime, want=None):
    """The installed version that matches `want`, else the first one found, else None."""
    versions = installed(runtime)
    return next((v for v in versions if matches(want, v)), versions[0] if versions else None) if want \
        else (versions[0] if versions else None)


def matches(want, got):
    return got is not None and (got == want or got.startswith(want + "."))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default=".migration/profile.yaml")
    a = ap.parse_args(argv)
    profile = yaml.safe_load(pathlib.Path(a.profile).read_text(encoding="utf-8")) or {}
    problems, ok = [], []
    for runtime, want, side in checked(profile):
        got = actual(runtime, want)
        label = runtime if side == "target" else f"{runtime} (source)"
        if matches(want, got):
            ok.append(f"{label} {got}")
        else:
            problems.append(f"runtime {label}: profile declares {want}, found {got or 'none on PATH'}")
    for p in problems:
        print(p, file=sys.stderr)
    print(f"runtimes {'OK' if not problems else 'MISMATCH'}: " + (", ".join(ok) or "none declared"))
    return 1 if problems else 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
