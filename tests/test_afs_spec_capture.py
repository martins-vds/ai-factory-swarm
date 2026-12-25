"""Captures (ADR-0105 amendment): a value the target generates, used later in the case. M7: #89's write contract
("createdDate set on create, unchanged by PUT"; Location names the created book) couldn't be pinned without them."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import afs_spec_capture as cap  # noqa: E402

TARGET = r'''
import http.server, json, sys, itertools, datetime
BOOKS, IDS = {}, itertools.count(7)
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, status, obj=None, extra=()):
        b = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json")
        for k, v in extra: self.send_header(k, v)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n = int(self.headers.get("Content-Length") or 0); return json.loads(self.rfile.read(n) or b"{}")
    def raw_post(self):
        n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n)
        try:
            return json.loads(raw), None
        except ValueError:
            return None, {"type": "about:blank", "title": "Malformed JSON", "status": 400}
    def do_GET(self):
        if self.path == "/health": return self.reply(200, {})
        book = BOOKS.get(self.path.rsplit("/", 1)[-1])
        return self.reply(200, book) if book else self.reply(404)
    def do_POST(self):
        if self.path == "/reset": BOOKS.clear(); return self.reply(204)
        b, problem = self.raw_post()
        if problem: return self.reply(400, problem, extra=[("Content-Type", "application/problem+json")])
        i = str(next(IDS))
        BOOKS[i] = {"id": int(i), "title": b["title"], "createdDate": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        return self.reply(201, BOOKS[i], extra=[("Location", f"/api/books/{i}")])
    def do_PUT(self):
        i = self.path.rsplit("/", 1)[-1]
        if i not in BOOKS: return self.reply(404, {"error": "missing"} if "--noisy404" in sys.argv else None)
        b = self.body(); BOOKS[i]["title"] = b["title"]
        if "--bug" in sys.argv: BOOKS[i]["createdDate"] = "1900-01-01T00:00:00+00:00"
        return self.reply(200, BOOKS[i])
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

CASES = [
    {"title": "Creating answers 201 with a Location naming the new book", "rule": ["create"],
     "when": {"http": {"method": "POST", "path": "/api/books", "json": {"title": "Dune"}}},
     "then": {"status": 201, "headers": {"location": "/api/books/${response.id}"},
              "schema": {"type": "object", "required": ["createdDate"],
                         "properties": {"createdDate": {"type": "string", "format": "date-time"}}}}},
    {"title": "Updating keeps createdDate", "rule": ["update"],
     "given": {"requests": [{"method": "POST", "path": "/api/books", "json": {"title": "Dune"},
                             "capture": {"id": "id", "created": "createdDate", "where": "headers.location"}}]},
     "when": {"http": {"method": "PUT", "path": "${where}", "json": {"title": "Dune Messiah"}}},
     "then": {"status": 200, "json": {"id": "${id}", "title": "Dune Messiah", "createdDate": "${created}"}}},
]


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Captures(unittest.TestCase):
    def repo(self, bug=False, cases=CASES, flags=""):
        d = pathlib.Path(tempfile.mkdtemp())
        port = free_port()
        (d / "app.py").write_text(TARGET)
        serve = {"start": f"exec {sys.executable} app.py {{port}}" + (" --bug" if bug else "") + flags, "port": port,
                 "ready": "/health", "ready_timeout": 20,
                 "reset": f"{sys.executable} -c \"import urllib.request as u; u.urlopen(u.Request('http://localhost:{port}/reset', method='POST'))\""}
        mig = d / ".migration"
        (mig / "ledger").mkdir(parents=True)
        (mig / "profile.yaml").write_text(yaml.safe_dump({"spec": {"adapter": "http", "serve": serve}}))
        (mig / "ledger/books.write.yaml").write_text(yaml.safe_dump({
            "id": "books.write", "status": "migrated", "characterization_tier": "A",
            "rules": [{"id": "create", "rule": "creates"}, {"id": "update", "rule": "updates"}]}))
        (mig / "spec/books").mkdir(parents=True)
        (mig / "spec/books/write.yaml").write_text(yaml.safe_dump({"capability": "books.write", "cases": cases}))
        return d

    def run_spec(self, d):
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-spec"), "run"], cwd=d, capture_output=True,
                              text=True, env=env, timeout=120)

    def test_generated_values_are_captured_and_checked(self):
        r = self.run_spec(self.repo())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_update_that_changes_createdDate_fails(self):
        r = self.run_spec(self.repo(bug=True))
        self.assertEqual(r.returncode, 1)
        self.assertIn("1900-01-01", r.stdout + r.stderr)

    def test_a_setup_request_clock_is_refused_over_http_not_dropped(self):
        case = json.loads(json.dumps(CASES[1]))
        case["given"]["requests"][0]["clock"] = "2026-01-01"
        r = self.run_spec(self.repo(cases=[case]))
        self.assertEqual(r.returncode, 1)
        self.assertIn("sets `clock`, which this adapter can't apply", r.stdout + r.stderr)


    MISSING = [{"title": "Updating a missing book answers 404 with an empty body", "rule": ["update"],
                "when": {"http": {"method": "PUT", "path": "/api/books/999", "json": {"title": "x"}}},
                "then": {"status": 404, "empty": True}}]

    def test_an_empty_body_is_asserted(self):
        self.assertEqual(self.run_spec(self.repo(cases=self.MISSING)).returncode, 0)
        r = self.run_spec(self.repo(cases=self.MISSING, flags=" --noisy404"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("empty: expected no body", r.stdout + r.stderr)


    MALFORMED = [{"title": "Malformed JSON answers 400 with a problem body", "rule": ["create"],
                  "when": {"http": {"method": "POST", "path": "/api/books", "body": '{"title": "Dune"',
                                    "headers": {"Content-Type": "application/json"}}},
                  "then": {"status": 400, "json": {"title": "Malformed JSON", "status": 400}}}]

    def test_a_raw_body_is_sent_exactly_as_written(self):
        r = self.run_spec(self.repo(cases=self.MALFORMED))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_body_and_json_together_are_refused_by_the_schema(self):
        case = json.loads(json.dumps(self.MALFORMED[0]))
        case["when"]["http"]["json"] = {"title": "x"}
        r = self.run_spec(self.repo(cases=[case]))
        self.assertEqual(r.returncode, 1)


class Unit(unittest.TestCase):
    def test_fill_keeps_types_and_refuses_unknown_names(self):
        self.assertEqual(cap.fill({"id": "${id}", "p": "/b/${id}"}, {"id": 7}), {"id": 7, "p": "/b/7"})
        with self.assertRaises(cap.CaptureError):
            cap.fill("${nope}", {"id": 7})
        with self.assertRaises(cap.CaptureError):
            cap.fill("${response.id}", {})                  # only `then` has an answer

    def test_examples_placeholders_leave_captures_alone(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_spec_m", str(ROOT / "tools/afs-spec"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_spec_m", loader))
        loader.exec_module(m)
        self.assertEqual(m.substitute("/b/${id}/{n}", {"n": 2}), "/b/${id}/2")


if __name__ == "__main__":
    unittest.main()
