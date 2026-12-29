"""tools/data_snapshot.py and java/JdbcSnapshot.java (ADR-0032): making, describing and fetching snapshots."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import data_reconcile  # noqa: E402
import data_snapshot as ds  # noqa: E402


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_manifest_describes_csvs_and_passes_the_check(self):
        snap = self.d / "snap"
        snap.mkdir()
        (snap / "CARGO.csv").write_text('ID,NOTE\n1,"two\nlines"\n2,\\N\n', encoding="utf-8")
        doc = ds.write_manifest(snap, "derby", "ops")
        self.assertEqual(doc["tables"]["CARGO"]["rows"], 2, "a quoted newline is one row")
        self.assertEqual(data_reconcile.check_snapshot(snap)[1], [])

    def test_manifest_refuses_an_empty_folder(self):
        with self.assertRaises(ds.SnapshotError):
            ds.write_manifest(self.d, "derby", "ops")

    def test_driver_is_checked_against_its_pin(self):
        repo = self.d / "m2" / "org" / "example" / "drv" / "1.0"
        repo.mkdir(parents=True)
        (repo / "drv-1.0.jar").write_bytes(b"jar bytes")
        good = hashlib.sha256(b"jar bytes").hexdigest()
        orig, ds.MAVEN = ds.MAVEN, (self.d / "m2").as_uri()
        try:
            cache = self.d / "cache"
            cache.mkdir()
            self.assertTrue(ds.driver_jar(f"org.example:drv:1.0@{good}", cache).exists())
            (cache / "drv-1.0.jar").unlink()
            with self.assertRaises(ds.SnapshotError):
                ds.driver_jar("org.example:drv:1.0@" + "0" * 64, cache)
        finally:
            ds.MAVEN = orig

    def test_export_refuses_a_folder_with_files(self):
        out = self.d / "out"
        out.mkdir()
        (out / "old.csv").write_text("x\n")
        self.assertEqual(ds.main(["export", "--jdbc-url", "jdbc:x", "--driver-jar", "x.jar", "--out", str(out)]), 1)

    def test_fetch_downloads_the_newest_successful_run(self):
        calls = []

        def gh(*args):
            calls.append(args)
            if args[:2] == ("run", "list"):
                return "4242"
            dest = pathlib.Path(args[args.index("--dir") + 1])
            (dest / "manifest.json").write_text(json.dumps({"tables": {"A": {}}, "taken_at": "t", "taken_by": "ops"}))
            return ""
        orig, ds.gh = ds.gh, gh
        try:
            self.assertEqual(ds.main(["fetch", "--repo", "o/r", "--dir", str(self.d / "snap")]), 0)
        finally:
            ds.gh = orig
        self.assertIn("--status", calls[0])
        self.assertEqual(calls[1][:2], ("run", "download"))

    def test_fetch_without_any_snapshot_run_says_who_makes_one(self):
        orig, ds.gh = ds.gh, lambda *a: ""
        try:
            self.assertEqual(ds.main(["fetch", "--repo", "o/r", "--dir", str(self.d / "s")]), 1)
        finally:
            ds.gh = orig


@unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "needs a JDK")
class JdbcSnapshotJavaTest(unittest.TestCase):
    def test_csv_encoding_selftest(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["javac", "-d", tmp, str(ROOT / "tools/java/JdbcSnapshot.java")], check=True,
                           capture_output=True)
            r = subprocess.run(["java", "-cp", tmp, "JdbcSnapshot", "--selftest"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("selftest ok", r.stdout)


class GhRetryTest(unittest.TestCase):
    """Concurrent sessions share one token; a rate-limited fetch waits and retries instead of leaving the
    agent without its snapshot (eval p5r-r2/r3)."""

    def test_a_rate_limit_is_retried_and_another_error_is_not(self):
        from unittest import mock
        limited = mock.Mock(returncode=1, stderr="HTTP 403: API rate limit exceeded for installation", stdout="")
        ok = mock.Mock(returncode=0, stdout="42\n", stderr="")
        with mock.patch.object(ds.subprocess, "run", side_effect=[limited, ok]), mock.patch.object(ds.time, "sleep"):
            self.assertEqual(ds.gh("run", "list"), "42")
        other = mock.Mock(returncode=1, stderr="HTTP 404: Not Found", stdout="")
        with mock.patch.object(ds.subprocess, "run", return_value=other) as run, mock.patch.object(ds.time, "sleep"):
            with self.assertRaises(ds.SnapshotError):
                ds.gh("run", "list")
            self.assertEqual(run.call_count, 1)
        with mock.patch.object(ds.subprocess, "run", return_value=limited) as run, mock.patch.object(ds.time, "sleep"):
            with self.assertRaises(ds.SnapshotError):
                ds.gh("run", "list", waits=(1, 1))
            self.assertEqual(run.call_count, 3)


if __name__ == "__main__":
    unittest.main()


class LocalDbSnapshotTest(unittest.TestCase):
    """M7 (stand-in #245): a LocalDB the legacy app seeds on start-up, exported over ODBC on a Windows runner."""

    def test_export_dbapi_writes_the_pipeline_format_and_passes_the_check(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            conn = sqlite3.connect(":memory:")
            conn.execute("CREATE TABLE Books (Id INTEGER PRIMARY KEY, Title TEXT, ISBN TEXT, IsActive INTEGER)")
            conn.executemany("INSERT INTO Books VALUES (?, ?, ?, ?)",
                             [(2, "Design Patterns: Elements, of OO", None, 1), (1, 'Say "hi"', "", 0)])
            ds.export_dbapi(conn, d, ["Books"])
            text = pathlib.Path(d, "Books.csv").read_text()
            self.assertEqual(text.splitlines()[0], "Id,Title,ISBN,IsActive")
            self.assertEqual(text.splitlines()[1], '1,"Say ""hi""",,0')                  # key order; '' stays ''
            self.assertEqual(text.splitlines()[2], '2,"Design Patterns: Elements, of OO",\\N,1')   # NULL is \N
            a = argparse.Namespace(engine="sqlserver-localdb", taken_by="t", database=None)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ds.finish(pathlib.Path(d), a), 0)
            self.assertIn("AFS-RESULT gate=data-snapshot tables=1 rows=2 problems=0", out.getvalue())

    def test_the_newest_sql_server_odbc_driver_is_chosen(self):
        self.assertEqual(ds.odbc_driver(["SQL Server", "ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"]),
                         "ODBC Driver 18 for SQL Server")
        with self.assertRaises(ds.SnapshotError):
            ds.odbc_driver(["SQL Server", "PostgreSQL Unicode"])

    def test_seed_builds_starts_waits_and_stops_the_app(self):
        import socket
        with tempfile.TemporaryDirectory() as d:
            src = pathlib.Path(d, "src")
            src.mkdir()
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            (src / "app.py").write_text(
                "import http.server, pathlib, sys\n"
                "pathlib.Path('seeded.db').write_text('7 books')\n"
                "class H(http.server.BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n        self.send_response(200); self.end_headers()\n"
                "    def log_message(self, *a): pass\n"
                "http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n")
            rec = pathlib.Path(d, "recorder.json")
            rec.write_text(json.dumps({"shell": "bash", "build": ["test -f app.py"], "port": port, "ready": "/",
                                       "ready_timeout": 20, "start": f"exec {sys.executable} app.py {{port}}"}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = ds.main(["seed", "--recorder", str(rec), "--source", str(src)])
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual((src / "seeded.db").read_text(), "7 books")
            self.assertIn("AFS-RESULT gate=data-seed verdict=pass", out.getvalue())

    def test_seed_runs_the_app_source_lock_names(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / ".migration").mkdir()
            (root / ".migration/source.lock").write_text("repo: o/r\nsha: abc\npath: shared-legacy-app\n")
            (root / ".source/other-app").mkdir(parents=True)
            rec = root / "recorder.json"
            rec.write_text(json.dumps({"start": "true", "ready": "/"}))
            cwd = os.getcwd()
            os.chdir(root)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(ds.main(["seed", "--recorder", str(rec)]), 1)
            finally:
                os.chdir(cwd)
            self.assertIn("no source app at .source/shared-legacy-app", out.getvalue())   # not the repo root

    def test_seed_without_a_source_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d, "recorder.json")
            rec.write_text(json.dumps({"start": "true", "ready": "/"}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ds.main(["seed", "--recorder", str(rec), "--source", str(pathlib.Path(d, "no"))]), 1)
            self.assertIn("no source app at", out.getvalue())
