#!/usr/bin/env python3
"""package_worker.py: build the afs-worker release archive (ADR-0080, docs/local-workers.md).

    python3 tools/package_worker.py --version 0.1.0 --out dist

writes dist/afs-worker-0.1.0.tar.gz and dist/afs-worker-0.1.0.tar.gz.sha256. The archive holds only what a
worker machine needs, under one folder afs-worker-<version>/, so the machine never clones the harness. It is
reproducible: the same sources and version give the same bytes (sorted entries, fixed times and owners).
"""
import argparse
import gzip
import hashlib
import io
import pathlib
import re
import sys
import tarfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
# archive name -> source in the harness
CONTENTS = {
    "afs-worker": "tools/afs-worker",
    "afs_trace.py": "tools/afs_trace.py",
    "afs-worker.sh": "tools/afs-worker.sh",
    "requirements.txt": "tools/afs-worker.requirements.txt",
    "config.example.yaml": "tools/afs-worker.config.example.yaml",
    "README.md": "docs/local-workers.md",
}
EXECUTABLE = {"afs-worker", "afs-worker.sh"}
VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def build(version, out, root=ROOT):
    if not VERSION.match(version):
        raise ValueError(f"version {version!r} isn't MAJOR.MINOR.PATCH")
    top = f"afs-worker-{version}"
    files = {name: (root / src).read_bytes() for name, src in CONTENTS.items()}
    files["VERSION"] = f"{version}\n".encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mtime, info.uid, info.gid, info.uname, info.gname = len(files[name]), 0, 0, 0, "", ""
            info.mode = 0o755 if name in EXECUTABLE else 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{top}.tar.gz"
    with open(archive, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as gz:
        gz.write(raw.getvalue())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / f"{top}.tar.gz.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", default="dist")
    a = ap.parse_args(argv)
    try:
        archive = build(a.version.removeprefix("afs-worker-v").removeprefix("v"), a.out)
    except (ValueError, OSError) as e:
        print(f"package_worker: {e}", file=sys.stderr)
        return 1
    print(archive)
    return 0


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
