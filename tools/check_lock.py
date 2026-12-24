#!/usr/bin/env python3
"""Check skills.lock.json, the pinned built-in skill menu.

Offline checks (always): structure, 40-char commits, known sources and roles, unique names, licenses in
the redistribution allow-list (or the skill marked `needs-license`), vendored skills present with a
PROVENANCE.md, patches present.
--remote: also verify, at each pinned commit, that every path exists upstream (needs git + network).

Exit 1 on errors; `needs-license` items are reported as warnings.
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from afs_fetch import shallow_fetch  # noqa: E402
ARCHITECTURES = {"x86_64", "aarch64"}
ALLOWED_LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "CC0-1.0"}
ROLES = {"program-orchestrator", "analyst", "characterizer", "planner",
         "migrator", "specialist-migrator", "verifier", "auditor"}
INSTALL = {"upstream", "vendored", "harness"}
SHA = re.compile(r"^[0-9a-f]{40}$")


def path_exists_remote(repo, commit, path, cache):
    if repo not in cache:
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", d], check=True)
        shallow_fetch(d, repo, commit, "--filter=blob:none")
        cache[repo] = d
    return subprocess.run(["git", "-C", cache[repo], "cat-file", "-e", f"{commit}:{path}" if path != "." else commit],
                          capture_output=True).returncode == 0


SIDES = {"source", "target"}
LAYERS = {"language", "framework", "bridge"}


def pack_shape_errors(pack):
    """ADR-0100: a stack pack names its layer and the declared stacks it matches, per side."""
    errors = []
    if pack.get("layer") not in LAYERS:
        errors.append(f"stack pack {pack.get('stack')}: layer must be one of {sorted(LAYERS)}")
    matches = pack.get("matches")
    if not isinstance(matches, dict) or not matches or set(matches) - SIDES \
            or not all(isinstance(v, list) and v and all(isinstance(x, str) for x in v) for v in matches.values()):
        errors.append(f"stack pack {pack.get('stack')}: matches must map source and/or target to stack patterns")
    for t in pack.get("dotnet_tools") or []:
        name = t.get("name", "?")
        if not t.get("command"):
            errors.append(f"dotnet tool {name}: needs `command`, the executable it installs")
        if t.get("license") not in ALLOWED_LICENSES:
            errors.append(f"dotnet tool {name}: license '{t.get('license')}' not allowed")
        nuget, src, build = t.get("nuget") or {}, t.get("source") or {}, t.get("build") or {}
        if nuget:
            if not (nuget.get("package_id") and nuget.get("version")):
                errors.append(f"dotnet tool {name}: nuget needs package_id and version (pinned)")
        elif not (SHA.match(src.get("commit", "")) and src.get("repo") and build.get("project")
                  and build.get("package_id") and build.get("version")):
            errors.append(f"dotnet tool {name}: give nuget {{package_id, version}}, or source {{repo, 40-char commit}} "
                          "and build {project, package_id, version}")
    for t in pack.get("host_tools") or []:      # M7: a CLI the session needs, from a pinned release download
        name = t.get("name", "?")
        if not (t.get("command") and t.get("version")):
            errors.append(f"host tool {name}: needs `command` and a pinned `version`")
        if t.get("license") not in ALLOWED_LICENSES:
            errors.append(f"host tool {name}: license '{t.get('license')}' not allowed")
        assets = t.get("assets") or {}
        if not assets:
            errors.append(f"host tool {name}: needs `assets`, a download per machine architecture")
        for arch, a in assets.items():
            if not (str(a.get("url", "")).startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", a.get("sha256", ""))):
                errors.append(f"host tool {name} ({arch}): an asset needs an https `url` and its `sha256`")
    for key in ("enrich", "require"):
        extra = set(((pack.get("graph") or {}).get(key) or {})) - SIDES
        if extra:
            errors.append(f"stack pack {pack.get('stack')}: graph.{key} has unknown side(s) {sorted(extra)}")
    return errors


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lock", default=str(ROOT / "skills.lock.json"))
    ap.add_argument("--remote", action="store_true")
    ap.add_argument("--skip-private", action="store_true", help="with --remote: skip sources marked private (CI)")
    ap.add_argument("--base", help="built-in lock to check a stack pack against (no duplicate names)")
    a = ap.parse_args()
    lock = json.loads(pathlib.Path(a.lock).read_text(encoding="utf-8"))
    errors, warnings = [], []
    sources = lock.get("sources", {})

    for sid, s in sources.items():
        if not SHA.match(s.get("commit", "")):
            errors.append(f"source {sid}: commit must be a 40-char SHA")
        if not s.get("licenseEvidence"):
            errors.append(f"source {sid}: licenseEvidence is required")

    names = set()
    entries = [("skill", e) for e in lock.get("skills", [])] + [("plugin", e) for e in lock.get("plugins", [])]
    known_base = set()
    if a.base:  # a stack pack may not reuse a built-in menu name
        errors += pack_shape_errors(lock)
        base = json.loads(pathlib.Path(a.base).read_text(encoding="utf-8"))
        known_base = {e["name"] for e in base.get("skills", []) + base.get("plugins", [])}
    for kind, e in entries:
        if e.get("name") in known_base:
            errors.append(f"{kind} {e['name']}: already in the built-in menu")
    for kind, e in entries:
        name = e.get("name", "?")
        if name in names:
            errors.append(f"{kind} {name}: duplicate name")
        names.add(name)
        bad_roles_early = None
        if kind == "skill" and e.get("install") == "harness":
            if not (ROOT / e.get("path", "") / "SKILL.md").exists():
                errors.append(f"skill {name}: harness skill missing {e.get('path')}/SKILL.md")
            if not e.get("roles") or set(e.get("roles", [])) - ROLES:
                errors.append(f"skill {name}: roles must be non-empty and known")
            continue
        src = sources.get(e.get("source"))
        if src is None:
            errors.append(f"{kind} {name}: unknown source '{e.get('source')}'")
            continue
        bad_roles = set(e.get("roles", [])) - ROLES
        workflow_only = kind == "plugin" and e.get("workflow_only") is True   # built by workflows, no agent loads it
        if (not e.get("roles") and not workflow_only) or bad_roles:
            errors.append(f"{kind} {name}: roles must be non-empty and known (bad: {sorted(bad_roles)})")
        if kind == "skill" and e.get("install") not in INSTALL:
            errors.append(f"skill {name}: install must be one of {sorted(INSTALL)}")
        lic = e.get("license", src["license"])  # a skill may carry its own license inside an unlicensed repo
        if e.get("license") and not e.get("licenseEvidence"):
            errors.append(f"{kind} {name}: a per-skill license needs licenseEvidence")
        if lic not in ALLOWED_LICENSES:
            if e.get("status") == "needs-license":
                warnings.append(f"{kind} {name}: license '{lic}' — needs a license before shipping")
            else:
                errors.append(f"{kind} {name}: license '{lic}' is not redistributable; mark status needs-license or remove")
        if kind == "skill" and e.get("install") == "vendored":
            d = ROOT / "skills" / name
            for f in ("SKILL.md", "PROVENANCE.md", "LICENSE"):
                if not (d / f).exists():
                    errors.append(f"skill {name}: vendored copy missing skills/{name}/{f}")
        for p in e.get("patches", []):
            if not (ROOT / "patches" / p).exists():
                errors.append(f"{kind} {name}: patch patches/{p} not found")

    for t in lock.get("tools", []):
        if t.get("license") not in ALLOWED_LICENSES:
            errors.append(f"tool {t.get('name')}: license '{t.get('license')}' not allowed")
        # ADR-0086: one build per machine architecture; `asset` is the x86_64 one cloud runners use
        assets = t.get("assets")
        if assets is not None:
            unknown = sorted(set(assets) - ARCHITECTURES)
            if unknown:
                errors.append(f"tool {t.get('name')}: assets for unknown architectures {unknown} "
                              f"(known: {sorted(ARCHITECTURES)})")
            if assets.get("x86_64") != t.get("asset"):
                errors.append(f"tool {t.get('name')}: asset must be assets.x86_64, the build cloud runners use")

    if a.remote:
        cache = {}
        for kind, e in entries:
            src = sources.get(e.get("source"))
            if e.get("install") == "harness":
                continue
            if e.get("status") == "needs-license" or (src and src.get("private") and a.skip_private):
                warnings.append(f"{kind} {e['name']}: remote check skipped (private or unlicensed source)")
                continue
            if src and e.get("licenseEvidence", "").endswith("LICENSE") and e.get("license") and \
                    not path_exists_remote(src["repo"], src["commit"], e["licenseEvidence"], cache):
                errors.append(f"{kind} {e['name']}: {e['licenseEvidence']} not found in {src['repo']}@{src['commit'][:7]}")
            if src and not path_exists_remote(src["repo"], src["commit"], e["path"], cache):
                errors.append(f"{kind} {e['name']}: {e['path']} not found in {src['repo']}@{src['commit'][:7]}")

    for w in warnings:
        print("warning:", w)
    for err in errors:
        print("error:", err, file=sys.stderr)
    print(f"{len(entries)} entries, {len(sources)} sources: {len(errors)} error(s), {len(warnings)} warning(s)"
          + (" [remote paths verified]" if a.remote else ""))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
