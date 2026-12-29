#!/usr/bin/env python3
"""Make, describe and fetch data snapshots in the afs-data-pipeline format (ADR-0032).

  data_snapshot.py export --jdbc-url URL (--driver group:artifact:version[@sha256] | --driver-jar PATH)
                          --out DIR [--schema S] [--engine NAME] [--taken-by WHO]
      Export every table of a JDBC database with the harness's JdbcSnapshot (java/JdbcSnapshot.java),
      write manifest.json, then check the snapshot (`data_reconcile.py snapshot`). Needs a JDK (javac)
      on PATH or in JAVA_HOME; the driver comes from Maven Central unless given as a jar. Pin it with
      `@<sha256>`; an unpinned driver prints its hash so it can be pinned.

  data_snapshot.py seed [--recorder .migration/harness/recorder.json] [--source .source]
      Run the legacy app once through the source pack's recorder: build, start, wait for its first answer, stop.
      For a database the app itself creates and seeds on start-up (M7: LocalDB in Application_Start).

  data_snapshot.py export-odbc --server S [--attach-glob GLOB] [--database D] [--schema dbo] [--exclude T]
                               --out DIR [--engine NAME]
      Export every base table of a SQL Server database (LocalDB too, with an attached .mdf) over ODBC (pyodbc;
      the newest installed 'ODBC Driver N for SQL Server'), write manifest.json, then check the snapshot.

  data_snapshot.py manifest DIR [--engine NAME] [--taken-by WHO]
      Write manifest.json for CSVs some other exporter wrote.

  data_snapshot.py fetch --repo OWNER/REPO [--dir DIR]
      Download the newest successful `afs-snapshot` artifact (from the AFS data snapshot workflow) into
      DIR (default: the profile's data.snapshot_dir). Copilot setup steps run this so data tickets
      start with the snapshot; agents never make one.

Production data stays out of git: DIR is gitignored by bootstrap. Standard library + PyYAML; `fetch`
uses `gh`.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

HERE = pathlib.Path(__file__).resolve().parent
MAVEN = os.environ.get("AFS_MAVEN_REPO", "https://repo1.maven.org/maven2")
PROFILE = pathlib.Path(".migration/profile.yaml")
WORKFLOW = "afs-snapshot.yml"
ARTIFACT = "afs-snapshot"


class SnapshotError(Exception):
    pass


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def write_manifest(folder, engine, taken_by, database=None):
    folder = pathlib.Path(folder)
    tables = {}
    for f in sorted(folder.glob("*.csv")):
        with open(f, newline="", encoding="utf-8") as fh:
            rows = sum(1 for _ in csv.reader(fh)) - 1
        tables[f.stem] = {"rows": max(rows, 0), "sha256": sha256(f)}
    if not tables:
        raise SnapshotError(f"{folder}: no CSV files to describe")
    doc = {"source": {"engine": engine, **({"database": database} if database else {})}, "taken_at": now(),
           "taken_by": taken_by, "null": "\\N", "tables": tables}
    (folder / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def driver_jar(spec, cache):
    """A Maven coordinate `group:artifact:version[@sha256]` → a local jar, checked against the pin."""
    coord, _, pin = spec.partition("@")
    parts = coord.split(":")
    if len(parts) != 3:
        raise SnapshotError(f"--driver {spec!r}: expected group:artifact:version[@sha256]")
    group, artifact, version = parts
    jar = pathlib.Path(cache) / f"{artifact}-{version}.jar"
    if not jar.exists():
        url = f"{MAVEN}/{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.jar"
        with urllib.request.urlopen(url, timeout=120) as r, open(jar, "wb") as out:
            shutil.copyfileobj(r, out)
    got = sha256(jar)
    if pin and got != pin:
        raise SnapshotError(f"driver {coord}: sha256 {got} differs from the pin {pin}")
    if not pin:
        print(f"warning: driver {coord} is not pinned; pin it as {coord}@{got}", file=sys.stderr)
    return jar


def jdk_tool(name):
    home = os.environ.get("JAVA_HOME")
    if home and (pathlib.Path(home) / "bin" / name).exists():
        return str(pathlib.Path(home) / "bin" / name)
    found = shutil.which(name)
    if not found:
        raise SnapshotError(f"{name} not found: put a JDK on PATH or set JAVA_HOME")
    return found


def export(a):
    out = pathlib.Path(a.out)
    if out.exists() and any(out.iterdir()):
        raise SnapshotError(f"{out} is not empty; a snapshot is written into a fresh folder")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="afs-snapshot-") as tmp:
        jar = pathlib.Path(a.driver_jar) if a.driver_jar else driver_jar(a.driver, tmp)
        classes = pathlib.Path(tmp) / "classes"
        classes.mkdir()
        subprocess.run([jdk_tool("javac"), "-d", str(classes), str(HERE / "java" / "JdbcSnapshot.java")], check=True)
        cp = os.pathsep.join([str(classes), str(jar)])
        cmd = [jdk_tool("java"), "-cp", cp, "JdbcSnapshot", a.jdbc_url, str(out)] + ([a.schema] if a.schema else [])
        r = subprocess.run(cmd)
        if r.returncode:
            raise SnapshotError(f"JdbcSnapshot exited {r.returncode}")
    doc = write_manifest(out, a.engine, a.taken_by, a.database)
    sys.path.insert(0, str(HERE))
    import data_reconcile
    _, problems = data_reconcile.check_snapshot(out)
    for p in problems:
        print(f"::error::snapshot {p}")
    rows = sum(t["rows"] for t in doc["tables"].values())
    print(f"AFS-RESULT gate=data-snapshot tables={len(doc['tables'])} rows={rows} problems={len(problems)}")
    return 1 if problems else 0


# ---------------------------------------------------------------- a legacy database only the app itself creates

def seed(a):
    """Run the legacy app once through the source pack's recorder (build, start, first answer, stop), so a database
    the app creates and seeds on start-up exists to export. M7: the stand-in's BookCatalog seeds LocalDB in
    Application_Start, on Windows, and has no other copy of its data (stand-in #245)."""
    sys.path.insert(0, str(HERE))
    import afs_serve
    try:
        rec = json.loads(pathlib.Path(a.recorder).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SnapshotError(f"{a.recorder}: no recorder ({e}); bootstrap writes it from the source stack pack") from e
    if not a.source:
        # the pinned repository may hold several apps; source.lock's `path` is this migration's (M7: from the
        # repository root the recorder found another app first, which answered 500 for 300 s)
        lock = pathlib.Path(".migration/source.lock")
        rel = ""
        if lock.is_file():
            import yaml
            rel = str((yaml.safe_load(lock.read_text(encoding="utf-8")) or {}).get("path") or "")
        a.source = str(pathlib.Path(".source") / rel) if rel else ".source"
    if not pathlib.Path(a.source).is_dir():
        raise SnapshotError(f"no source app at {a.source} (the snapshot workflow checks the pinned source out there)")
    proc = None
    try:
        for cmd in rec.get("build") or []:
            afs_serve.run(rec, cmd, a.source, "seed: build")
        proc = afs_serve.start(rec, a.source, "seed: start")
        afs_serve.wait_ready(rec, proc, "seed: ready")
    except afs_serve.ServeError as e:
        raise SnapshotError(str(e)) from e
    finally:
        afs_serve.stop(proc)
    print("AFS-RESULT gate=data-seed verdict=pass")
    return 0


def cell(value):
    """One CSV field in the afs-data-pipeline format: NULL is \\N, so NULL and '' stay different."""
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, datetime.datetime):
        return value.isoformat(sep=" ")
    return str(value)


def export_dbapi(conn, out, tables, quote=lambda name: f'"{name}"'):
    """Every table to `<table>.csv`, rows in key order (the first column), header first. `conn` is any DB-API 2
    connection, so the same code serves ODBC (SQL Server, LocalDB) and the tests' sqlite."""
    cur = conn.cursor()
    for table in tables:
        cur.execute(f"SELECT * FROM {quote(table)} ORDER BY 1")
        cols = [d[0] for d in cur.description]
        with open(pathlib.Path(out) / f"{table}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for row in cur.fetchall():
                w.writerow([cell(v) for v in row])


def odbc_driver(drivers):
    """The newest installed 'ODBC Driver N for SQL Server'."""
    found = sorted((int(d.split()[2]), d) for d in drivers
                   if d.startswith("ODBC Driver ") and d.endswith(" for SQL Server") and d.split()[2].isdigit())
    if not found:
        raise SnapshotError("no 'ODBC Driver N for SQL Server' is installed (GitHub's Windows runners have one)")
    return found[-1][1]


def export_odbc(a):
    out = pathlib.Path(a.out)
    if out.exists() and any(out.iterdir()):
        raise SnapshotError(f"{out} is not empty; a snapshot is written into a fresh folder")
    try:
        import pyodbc
    except ImportError as e:
        raise SnapshotError("export-odbc needs pyodbc (`pip install pyodbc`)") from e
    attach = ""
    if a.attach_glob:
        mdfs = sorted(pathlib.Path(".").glob(a.attach_glob))
        if len(mdfs) != 1:
            raise SnapshotError(f"--attach-glob {a.attach_glob!r} matched {len(mdfs)} files, expected 1: "
                                f"{', '.join(map(str, mdfs)) or 'none'} (did `seed` run?)")
        attach = f"AttachDbFilename={mdfs[0].resolve()};"
    # ODBC Driver 18 encrypts by default and checks the certificate; LocalDB's is self-signed (WSL on #470)
    trust = "TrustServerCertificate=yes;" if a.trust_server_certificate or a.server.lower().startswith("(localdb)") else ""
    conn_str = (f"Driver={{{a.driver or odbc_driver(pyodbc.drivers())}}};Server={a.server};{attach}"
                + (f"Database={a.database};" if a.database else "") + "Trusted_Connection=yes;" + trust)
    conn = pyodbc.connect(conn_str, autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_SCHEMA = ?",
                a.schema)
    tables = sorted(r[0] for r in cur.fetchall() if r[0] not in set(a.exclude or []))
    if not tables:
        raise SnapshotError(f"no tables in schema {a.schema} (excluded: {', '.join(a.exclude or []) or 'none'})")
    out.mkdir(parents=True, exist_ok=True)
    export_dbapi(conn, out, tables, quote=lambda t: f"[{a.schema}].[{t}]")
    return finish(out, a)


def finish(out, a):
    doc = write_manifest(out, a.engine, a.taken_by, a.database)
    sys.path.insert(0, str(HERE))
    import data_reconcile
    _, problems = data_reconcile.check_snapshot(out)
    for p in problems:
        print(f"::error::snapshot {p}")
    rows = sum(t["rows"] for t in doc["tables"].values())
    print(f"AFS-RESULT gate=data-snapshot tables={len(doc['tables'])} rows={rows} problems={len(problems)}")
    return 1 if problems else 0


RATE_LIMITED = ("rate limit exceeded", "secondary rate limit")


def gh(*args, waits=(20, 60, 120)):
    """Run gh; wait and retry while the API is rate limited. Concurrent Copilot sessions share one token, and
    the eval's DM sessions lost their snapshot to it (p5r-r2/r3), so the agent started without its input."""
    for wait in (*waits, None):
        r = subprocess.run(["gh", *args], capture_output=True, text=True)
        if not r.returncode:
            return r.stdout.strip()
        err = r.stderr.strip() or r.stdout.strip()
        if wait is None or not any(m in err.lower() for m in RATE_LIMITED):
            raise SnapshotError(f"gh {' '.join(args)}: {err}")
        print(f"data_snapshot: API rate limited; retrying in {wait}s", file=sys.stderr)
        time.sleep(wait)


def fetch(a):
    folder = a.dir
    if not folder:
        prof = yaml.safe_load(PROFILE.read_text(encoding="utf-8")) if PROFILE.exists() else {}
        folder = ((prof or {}).get("data") or {}).get("snapshot_dir") or ".migration/data/snapshot"
    run = gh("run", "list", "--repo", a.repo, "--workflow", WORKFLOW, "--status", "success", "--limit", "1",
             "--json", "databaseId", "--jq", ".[0].databaseId // empty")
    if not run:
        raise SnapshotError(f"no successful {WORKFLOW} run yet: the snapshot owner dispatches it")
    dest = pathlib.Path(folder)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    gh("run", "download", run, "--repo", a.repo, "--name", ARTIFACT, "--dir", str(dest))
    doc = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    print(f"snapshot from run {run}: {len(doc['tables'])} tables, taken {doc.get('taken_at')} by {doc.get('taken_by')}"
          f" → {dest}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--jdbc-url", required=True)
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument("--driver", help="Maven coordinate group:artifact:version[@sha256]")
    g.add_argument("--driver-jar")
    e.add_argument("--out", required=True)
    e.add_argument("--schema")
    e.add_argument("--engine", default="jdbc")
    e.add_argument("--database")
    e.add_argument("--taken-by", default=os.environ.get("GITHUB_ACTOR", "unknown"))
    m = sub.add_parser("manifest")
    m.add_argument("dir")
    m.add_argument("--engine", default="unknown")
    m.add_argument("--database")
    m.add_argument("--taken-by", default=os.environ.get("GITHUB_ACTOR", "unknown"))
    s_ = sub.add_parser("seed", help="run the legacy app once, so the database it creates and seeds exists")
    s_.add_argument("--recorder", default=".migration/harness/recorder.json")
    s_.add_argument("--source", help="the legacy app's folder (default: .source/<path from .migration/source.lock>)")
    o = sub.add_parser("export-odbc", help="every table of a SQL Server database (LocalDB too) over ODBC")
    o.add_argument("--server", required=True, help=r"e.g. (localdb)\MSSQLLocalDB")
    o.add_argument("--attach-glob", help="the .mdf to attach, e.g. '.source/**/App_Data/*.mdf' (exactly one)")
    o.add_argument("--database")
    o.add_argument("--driver", help="ODBC driver name (default: the newest 'ODBC Driver N for SQL Server')")
    o.add_argument("--trust-server-certificate", action="store_true",
                   help="accept a self-signed certificate (always on for (localdb) servers)")
    o.add_argument("--schema", default="dbo")
    o.add_argument("--exclude", action="append", help="a table to leave out, e.g. __MigrationHistory")
    o.add_argument("--out", required=True)
    o.add_argument("--engine", default="sqlserver")
    o.add_argument("--taken-by", default=os.environ.get("GITHUB_ACTOR", "unknown"))
    f = sub.add_parser("fetch")
    f.add_argument("--repo", required=True)
    f.add_argument("--dir")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "export":
            return export(a)
        if a.cmd == "seed":
            return seed(a)
        if a.cmd == "export-odbc":
            return export_odbc(a)
        if a.cmd == "manifest":
            doc = write_manifest(a.dir, a.engine, a.taken_by, a.database)
            print(f"manifest: {len(doc['tables'])} tables")
            return 0
        return fetch(a)
    except SnapshotError as e:
        print(f"::error::{e}")
        return 1


if __name__ == "__main__":
    import afs_trace
    afs_trace.run(main)
