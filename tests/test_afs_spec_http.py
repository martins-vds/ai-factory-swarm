"""afs-spec's HTTP adapter and replay.as (ADR-0105): the target as a running app, replayed on its own routes."""
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = ROOT / "tools" / "afs-spec"

# A migrated target in miniature: the legacy /Books/Details/{id} page is now GET /api/books/{id}, the legacy
# create form is POST /api/books, and /reset empties the store, as a serve config's reset would.
TARGET = r'''
import http.server, json, sys, urllib.parse
BOOKS = {"1": "Clean Code"}
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, status, body, ctype="text/html; charset=utf-8", extra=()):
        b = body.encode(); self.send_response(status); self.send_header("Content-Type", ctype)
        for k, v in extra: self.send_header(k, v)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/health": return self.reply(200, "ok")
        if self.path.startswith("/api/books/"):
            title = BOOKS.get(self.path.rsplit("/", 1)[1])
            return self.reply(200, f"<h2>{title}</h2>") if title else self.reply(404, "<p>Not found</p>")
        if self.path == "/api/books":
            return self.reply(200, json.dumps(sorted(BOOKS.values())), "application/json")
        self.reply(404, "")
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n).decode()
        if self.path == "/api/books":
            data = json.loads(raw) if "json" in (self.headers.get("Content-Type") or "") else \
                {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
            if not data.get("Title"): return self.reply(400, "<p>Title is required</p>")
            BOOKS[str(len(BOOKS) + 1)] = data["Title"]
            return self.reply(302, "", extra=[("Location", "/")])
        if self.path == "/reset":
            BOOKS.clear(); BOOKS["1"] = "Clean Code"; return self.reply(204, "")
        self.reply(404, "")
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

RECORDING = {
    "details-1": {"request": {"method": "GET", "path": "/Books/Details/1"},
                  "response": {"status": 200, "content_type": "text/html; charset=utf-8",
                               "body": "<html><body><h2>Clean Code</h2></body></html>"}},
    "details-missing": {"request": {"method": "GET", "path": "/Books/Details/9999"},
                        "response": {"status": 404, "content_type": "text/html; charset=utf-8",
                                     "body": "<p>Not found</p>"}},
    "create-active": {"request": {"method": "POST", "path": "/Books/Create", "form": {"Title": "Dune"}},
                      "response": {"status": 302, "content_type": "text/html; charset=utf-8", "body": "",
                                   "headers": {"location": "/"}}},
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HttpAdapter(unittest.TestCase):
    def repo(self, cases, serve_extra=None, reset=True):
        d = pathlib.Path(tempfile.mkdtemp())
        port = free_port()
        (d / "app.py").write_text(TARGET)
        serve = {"start": f"exec {sys.executable} app.py {{port}}", "port": port, "ready": "/health",
                 "ready_timeout": 20, **(serve_extra or {})}
        if reset:
            serve["reset"] = f"{sys.executable} -c \"import urllib.request as u; u.urlopen(u.Request('http://localhost:{port}/reset', method='POST'))\""
        mig = d / ".migration"
        (mig / "ledger").mkdir(parents=True)
        (mig / "profile.yaml").write_text(yaml.safe_dump({"spec": {"adapter": "http", "serve": serve}}))
        (mig / "ledger/books.catalog.yaml").write_text(yaml.safe_dump({
            "id": "books.catalog", "status": "migrated", "characterization_tier": "A",
            "rules": [{"id": "details", "rule": "a book's page"}, {"id": "create", "rule": "adds a book"}]}))
        (mig / "characterization").mkdir()
        (mig / "characterization/books.json").write_text(json.dumps(RECORDING))
        (mig / "spec/books").mkdir(parents=True)
        (mig / "spec/books/catalog.yaml").write_text(yaml.safe_dump({"capability": "books.catalog", "cases": cases}))
        return d

    def run_spec(self, d, *extra):
        env = dict(os.environ)
        env.pop("GITHUB_ACTIONS", None)
        r = subprocess.run([sys.executable, str(SPEC), "run", *extra], cwd=d, capture_output=True, text=True, env=env,
                           timeout=120)
        results = d / ".migration/runs/spec-results.json"
        return r, (json.loads(results.read_text()) if results.is_file() else None)

    DETAILS = {"title": "A book's page answers as the legacy page did", "rule": ["details"],
               "examples": {"columns": ["name", "id"], "rows": [["details-1", "1"], ["details-missing", "9999"]]},
               "when": {"replay": {"recording": ".migration/characterization/books.json", "exchange": "{name}",
                                   "as": {"path": "/api/books/{id}"}}},
               "then": {"replay": {"body": "text"}}}
    CREATE = {"title": "Creating a book redirects as the legacy form did", "rule": ["create"],
              "when": {"replay": {"recording": ".migration/characterization/books.json", "exchange": "create-active",
                                  "as": {"path": "/api/books", "form_as_json": True}}},
              "then": {"replay": {"body": "ignore"}, "headers": {"location": "/"}}}

    def test_recorded_exchanges_replay_against_the_running_target_on_its_own_routes(self):
        d = self.repo([self.DETAILS, self.CREATE])
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("gate=spec", r.stdout)
        cases = res["results"]
        self.assertEqual(len(cases), 3, res)
        self.assertTrue(all(c["passed"] for c in cases), res)

    def test_exchanges_records_each_request_and_response_with_credentials_masked(self):
        """#163: the target's raw exchanges, so a person can compare them with the legacy recordings."""
        listing = {"title": "The list after a create", "rule": ["create"],
                   "given": {"requests": [{"method": "POST", "path": "/api/books", "json": {"Title": "Dune"},
                                           "headers": {"x-functions-key": "s3cret"}}]},
                   "when": {"http": {"method": "GET", "path": "/api/books?code=k3y"}},
                   "then": {"status": 200, "json": ["Clean Code", "Dune"]}}
        d = self.repo([listing])
        (d / "app.py").write_text(TARGET.replace('if self.path == "/api/books":\n            return self.reply(200',
                                                 'if self.path.split("?")[0] == "/api/books":\n            return self.reply(200'))
        env = dict(os.environ, AFS_SPEC_EXCHANGES=str(d / "out/exchanges.json"))
        env.pop("GITHUB_ACTIONS", None)
        r = subprocess.run([sys.executable, str(SPEC), "run"], cwd=d, capture_output=True, text=True, env=env,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads((d / "out/exchanges.json").read_text())
        ex = doc["exchanges"]
        self.assertEqual([e["phase"] for e in ex], ["setup", "when"])
        self.assertTrue(all(e["case"] and e["case"].endswith("#1") for e in ex), ex)
        self.assertEqual(ex[0]["request"]["method"], "POST")
        self.assertEqual(json.loads(ex[0]["request"]["body"]), {"Title": "Dune"})
        self.assertEqual(ex[0]["request"]["headers"]["x-functions-key"], "***")
        self.assertNotIn("s3cret", (d / "out/exchanges.json").read_text())
        self.assertNotIn("k3y", (d / "out/exchanges.json").read_text())
        self.assertEqual(ex[1]["request"]["path"], "/api/books?code=%2A%2A%2A")
        self.assertEqual(ex[0]["response"]["status"], 302)
        self.assertEqual(json.loads(ex[1]["response"]["body"]), ["Clean Code", "Dune"])

    def test_a_property_case_runs_and_records_under_its_own_id(self):
        """Stand-in re-pin #172: a property case's samples have no id of their own, and recording one raised."""
        prop = {"title": "Every listed id answers", "rule": ["details"],
                "forall": {"id": {"one_of": ["1"]}},
                "when": {"http": {"method": "GET", "path": "/api/books/{id}"}},
                "then": {"status": 200, "text": ["Clean Code"]}}
        d = self.repo([prop])
        env = dict(os.environ, AFS_SPEC_EXCHANGES=str(d / "out/exchanges.json"))
        env.pop("GITHUB_ACTIONS", None)
        r = subprocess.run([sys.executable, str(SPEC), "run"], cwd=d, capture_output=True, text=True, env=env,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ex = json.loads((d / "out/exchanges.json").read_text())["exchanges"]
        self.assertTrue(ex and all(e["case"] and e["case"].endswith("#1") for e in ex), ex)

    def test_fail_fast_stops_at_the_first_failing_case(self):
        """C# spec mutation: one failing case kills a mutant, so the rest of the spec needn't run."""
        bad = {"title": "Wrong list", "rule": ["details"], "when": {"http": {"method": "GET", "path": "/api/books"}},
               "then": {"status": 200, "json": ["Nope"]}}
        d = self.repo([bad, dict(bad, title="Also wrong")])
        env = dict(os.environ, AFS_SPEC_FAIL_FAST="1")
        env.pop("GITHUB_ACTIONS", None)
        r = subprocess.run([sys.executable, str(SPEC), "run"], cwd=d, capture_output=True, text=True, env=env,
                           timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("AFS-RESULT gate=spec cases=1 failed=1", r.stdout)

    def test_a_wrong_answer_fails_with_the_recorded_and_actual_bodies(self):
        d = self.repo([self.DETAILS])
        (d / "app.py").write_text(TARGET.replace('BOOKS = {"1": "Clean Code"}', 'BOOKS = {"1": "Dirty Code"}')
                                  .replace('BOOKS["1"] = "Clean Code"', 'BOOKS["1"] = "Dirty Code"'))
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Dirty Code", r.stdout + r.stderr)

    def test_reset_runs_before_each_case_so_state_doesnt_leak(self):
        count = {"title": "The list has one book", "rule": ["details"],
                 "when": {"http": {"method": "GET", "path": "/api/books"}},
                 "then": {"status": 200, "json": ["Clean Code"]}}
        d = self.repo([self.CREATE, count])
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.repo([self.CREATE, count], reset=False)
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 1, "without reset, the create leaks into the next case")
        self.assertIn("cases share the app's state", r.stdout)

    def test_named_commands_set_up_a_case_and_can_be_its_action(self):
        """M7 stand-in #279: a data loader couldn't be specced on the HTTP adapter (given.commands, when.command)."""
        load = ("{py} -c \"import sys, json, http.client as h; c = h.HTTPConnection('localhost', {port}); "
                "[(c.request('POST', '/api/books', json.dumps({{'Title': t}}), {{'Content-Type': 'application/json'}}), "
                "c.getresponse().read()) for t in sys.argv[1:]]; print(json.dumps({{'loaded': len(sys.argv) - 1}}))\" {{args}}")
        loaded = {"title": "Loaded rows are what the API lists", "rule": ["details"],
                  "given": {"commands": [{"name": "data-load", "args": ["Dune", "Emma"]}]},
                  "when": {"http": {"method": "GET", "path": "/api/books"}},
                  "then": {"status": 200, "json": ["Clean Code", "Dune", "Emma"]}}
        acted = {"title": "The loader reports what it loaded", "rule": ["create"],
                 "when": {"command": {"name": "data-load", "args": ["Ulysses"]}},
                 "then": {"status": 0, "json": {"loaded": 1}}}
        d = self.repo([loaded, acted], serve_extra={"commands": {"data-load": "PLACEHOLDER"}})
        prof = d / ".migration/profile.yaml"
        doc = yaml.safe_load(prof.read_text())
        port = doc["spec"]["serve"]["port"]
        doc["spec"]["serve"]["commands"]["data-load"] = load.format(py=sys.executable, port=port)
        prof.write_text(yaml.safe_dump(doc))
        r, res = self.run_spec(d, "--exchanges", str(d / "ex.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ex = json.loads((d / "ex.json").read_text())
        ex = ex.get("exchanges", ex) if isinstance(ex, dict) else ex
        loads = [e for e in ex if "command" in e and e.get("phase") != "when"]
        acts = [e for e in ex if "command" in e and e.get("phase") == "when"]
        self.assertEqual(len(loads), 1, ex)              # the first case's given load, not the second case's when
        self.assertEqual(loads[0]["phase"], "setup")
        self.assertEqual(len(acts), 1)
        slow = {"title": "A hung command fails its case", "rule": ["create"],
                "when": {"command": {"name": "hang"}}, "then": {"status": 0, "text": ["done"]}}
        marker = d / "child-alive"
        # a child of the shell that would outlive a kill of the shell alone, touching a file after the timeout
        doc["spec"]["serve"]["commands"]["hang"] = (f"{sys.executable} -c 'import time, pathlib; time.sleep(5); "
                                                    f"pathlib.Path(\"{marker}\").touch()' & wait")
        doc["spec"]["serve"]["command_timeout"] = 2
        prof.write_text(yaml.safe_dump(doc))
        (d / ".migration/spec/books/catalog.yaml").write_text(yaml.safe_dump({"capability": "books.catalog",
                                                                            "cases": [slow]}))
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("timed out after 2s", r.stdout + r.stderr)
        import time
        time.sleep(5)
        self.assertFalse(marker.exists(), "the command's child process was ended with it")
        unknown = dict(loaded, given={"commands": [{"name": "data-export"}]})
        r, res = self.run_spec(self.repo([unknown]))
        self.assertEqual(r.returncode, 1)
        self.assertIn("doesn't name it", r.stdout + r.stderr)

    def test_setup_it_cannot_honour_fails_the_case_instead_of_being_skipped(self):
        case = dict(self.DETAILS, given={"clock": "2026-01-01"})
        d = self.repo([case])
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("can't fix a running app's clock", r.stdout + r.stderr)

    def test_given_state_reaches_the_reset_so_a_case_can_start_from_an_empty_catalog(self):
        """M7: BCR-101 couldn't hold both a seeded list and the empty active set: every case got the same reset."""
        empty = {"title": "No active books gives an empty list", "rule": ["details"], "given": {"state": "empty"},
                 "when": {"http": {"method": "GET", "path": "/api/books"}}, "then": {"status": 200, "json": []}}
        seeded = {"title": "The seeded list", "rule": ["details"],
                  "when": {"http": {"method": "GET", "path": "/api/books"}},
                  "then": {"status": 200, "json": ["Clean Code"]}}
        d = self.repo([empty, seeded], reset=False)
        prof = yaml.safe_load((d / ".migration/profile.yaml").read_text())
        port = prof["spec"]["serve"]["port"]
        (d / "reset.py").write_text(
            "import os, sys, urllib.request as u\n"
            "path = '/empty' if os.environ['AFS_SPEC_STATE'] == sys.argv[1] == 'empty' else '/reset'\n"
            f"u.urlopen(u.Request('http://localhost:{port}' + path, method='POST'))\n")
        prof["spec"]["serve"]["reset"] = f"{sys.executable} reset.py {{state}}"
        (d / ".migration/profile.yaml").write_text(yaml.safe_dump(prof))
        app = TARGET.replace('        if self.path == "/reset":',
                             '        if self.path == "/empty":\n'
                             '            BOOKS.clear(); return self.reply(204, "")\n'
                             '        if self.path == "/reset":')
        (d / "app.py").write_text(app)
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c["passed"] for c in res["results"]], [True, True])

    def test_a_state_without_a_reset_fails_the_case(self):
        case = dict(self.DETAILS, given={"state": "empty"})
        d = self.repo([case], reset=False)
        r, res = self.run_spec(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("has no `reset` to seed it with", r.stdout + r.stderr)

    def test_without_a_serve_config_it_says_where_one_comes_from(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import afs_spec_http
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, "spec.serve"):
                afs_spec_http.serve_config(d)

    def test_the_profile_adds_a_reset_to_the_packs_serve_block(self):
        """M7: BCR-102 couldn't wire its reset: the profile's spec.serve replaced the pack's block outright."""
        sys.path.insert(0, str(ROOT / "tools"))
        import afs_spec_http
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / ".migration/harness").mkdir(parents=True)
            (d / ".migration/harness/serve.json").write_text(json.dumps(
                {"start": "func start --port {port}", "port": 7071, "ready": "/", "ready_timeout": 300}))
            (d / ".migration/profile.yaml").write_text(yaml.safe_dump(
                {"spec": {"adapter": "http", "serve": {"reset": "dotnet run --project tests/Reset -- {state}"}}}))
            conf = afs_spec_http.serve_config(d)
            self.assertEqual(conf["start"], "func start --port {port}")
            self.assertEqual(conf["reset"], "dotnet run --project tests/Reset -- {state}")
            (d / ".migration/profile.yaml").write_text(yaml.safe_dump({"spec": {"serve": {"port": 7072}}}))
            self.assertEqual(afs_spec_http.serve_config(d)["port"], 7072)        # the profile's key wins
            (d / ".migration/harness/serve.json").unlink()
            with self.assertRaisesRegex(RuntimeError, "start and ready"):
                afs_spec_http.serve_config(d)                                   # a reset alone can't serve


class ReplayAs(unittest.TestCase):
    def test_as_changes_the_route_and_keeps_the_recorded_answer_as_the_oracle(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_spec_mod", str(SPEC))
        sp = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_spec_mod", loader))
        loader.exec_module(sp)
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d) / "r.json"
            rec.write_text(json.dumps(RECORDING))
            case = {"when": {"replay": {"recording": "r.json", "exchange": "create-active",
                                        "as": {"path": "/api/books", "form_as_json": True}}},
                    "then": {"replay": {"body": "ignore"}}, "given": {}}
            out = sp.resolve_replay(case, d)
        self.assertEqual(out["when"]["http"], {"method": "POST", "path": "/api/books", "json": {"Title": "Dune"}})
        self.assertEqual(out["then"]["status"], 302)
        self.assertIn("as POST /api/books", out["then"]["replay"]["source"])


if __name__ == "__main__":
    unittest.main()
