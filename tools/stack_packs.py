#!/usr/bin/env python3
"""Stack packs: which ones a profile selects, by side (ADR-0100). Bootstrap uses it to install a target, and
stack_gaps.py to report what the selected packs leave uncovered. The packs are `stacks/*.json` next to this
folder: the harness's own in its repository, `.migration/harness/stacks/` in a target."""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


LAYERS = ("language", "framework", "bridge")


def declared_stacks(profile):
    """{side: [stack names]} from the profile's source.stacks and target.stacks (a list, or lists by role)."""
    out = {}
    for side in ("source", "target"):
        stacks = (profile.get(side) or {}).get("stacks") or []
        entries = stacks if isinstance(stacks, list) else [e for v in stacks.values() for e in (v or [])]
        out[side] = [str(e).strip().lower() for e in entries]
    return out


def profile_skill_names(profile):
    names = set()

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            names.update(str(n) for n in node)
    walk(profile.get("skills") or {})
    return names


def select_packs(profile, stacks_dir=None, forced=()):
    """ADR-0100: the stack packs a profile selects, in layer order, then the packs given with --stack-pack.

    A language or framework pack is selected for each side where one of the profile's declared stacks matches one
    of its patterns; a bridge pack only when every side it names matches. A pack is also selected when the profile
    names one of its skills (an explicit need), for its skills alone. Returns (packs, unmatched): each pack carries
    `_sides`, the sides whose graph block applies, and `unmatched` lists the declared stacks no pack matched."""
    import fnmatch
    stacks_dir = pathlib.Path(stacks_dir or ROOT / "stacks")
    declared = declared_stacks(profile)
    named = profile_skill_names(profile)
    chosen, matched = {}, set()
    for path in sorted(stacks_dir.glob("*.json")):
        pack = json.loads(path.read_text(encoding="utf-8"))
        layer = pack.get("layer")
        if layer not in LAYERS:
            continue
        hits = {}
        for side, patterns in (pack.get("matches") or {}).items():
            got = [st for st in declared.get(side, []) if any(fnmatch.fnmatchcase(st, pat) for pat in patterns)]
            if got:
                hits[side] = got
        wanted = set(pack.get("matches") or {})
        sides = sorted(hits) if layer != "bridge" else (sorted(hits) if wanted and set(hits) == wanted else [])
        by_skill = any(sk["name"] in named for sk in pack.get("skills") or [])
        if sides or by_skill:
            for side in sides:
                matched.update((side, st) for st in hits[side])
                # stacks the pack knowingly handles without a pack of their own: build tools, servers, ORMs
                matched.update((side, st) for st in declared.get(side, [])
                               if any(fnmatch.fnmatchcase(st, pat) for pat in pack.get("covers") or []))
            chosen[pack["stack"]] = dict(pack, _sides=sides, _path=str(path))
    packs = sorted(chosen.values(), key=lambda p: (LAYERS.index(p["layer"]), p["stack"]))
    for f in forced:
        pack = json.loads(pathlib.Path(f).read_text(encoding="utf-8"))
        if pack["stack"] in chosen:
            continue
        packs.append(dict(pack, _sides=sorted((pack.get("graph") or {}).get("enrich") or {}), _path=str(f)))
        chosen[pack["stack"]] = pack
    unmatched = {side: [st for st in sts if (side, st) not in matched] for side, sts in declared.items()}
    return packs, unmatched


def recorder(packs, profile):
    """ADR-0104: how afs-record runs the legacy app: the source packs' `recorder` (in pack order), overridden key by
    key by the profile's characterization.recorder. None when neither says."""
    out = {}
    for p in packs or []:
        if "source" in (p.get("_sides") or []) and isinstance(p.get("recorder"), dict):
            out.update({k: v for k, v in p["recorder"].items() if k != "notes"})
    out.update(((profile or {}).get("characterization") or {}).get("recorder") or {})
    return out or None


def serve(packs, profile):
    """ADR-0105: how the HTTP spec adapter starts the target: the target packs' `serve` (in pack order). The
    profile's spec.serve, when set, is read by the adapter itself and wins. None when no pack says."""
    out = {}
    for p in packs or []:
        if "target" in (p.get("_sides") or []) and isinstance(p.get("serve"), dict):
            out.update({k: v for k, v in p["serve"].items() if k != "notes"})
    return out or None


def pack_graph(pack):
    """A pack's graph block, limited to the sides it was selected for (ADR-0100)."""
    want = pack.get("graph") or {}
    sides = pack.get("_sides")
    if sides is None:
        return want
    return {"enrich": {s: v for s, v in (want.get("enrich") or {}).items() if s in sides},
            "require": {s: v for s, v in (want.get("require") or {}).items() if s in sides}}


def main(argv=None):
    """Print the stack packs a profile selects, and its declared stacks no pack matches or covers."""
    import argparse
    import sys
    import yaml
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--profile", default=".migration/profile.yaml")
    a = ap.parse_args(argv)
    try:
        profile = yaml.safe_load(pathlib.Path(a.profile).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:    # M7: a missing profile was a traceback, not a message
        print(f"stack_packs: can't read {a.profile}: {e}", file=sys.stderr)
        return 2
    packs, unmatched = select_packs(profile)
    for p in packs:
        print(f"{p['stack']} ({p.get('layer', 'given')}, {'+'.join(p['_sides']) or 'skills only'})")
    for side, sts in unmatched.items():
        if sts:
            print(f"unmatched {side}: {', '.join(sts)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main, verdict=False)   # a report; stack_gaps.py --strict is the gate on what the packs leave out
