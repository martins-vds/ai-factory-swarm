"""afs-record: the legacy app's exchanges, recorded on the runner its source pack names (ADR-0104)."""
import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "afs-record"
sys.path.insert(0, str(ROOT / "tools"))

# A legacy app in miniature: a form page with an anti-forgery token and a session cookie, a POST that checks both
# and redirects, and an answer the test can change between runs.
APP = r'''
import http.server, os, sys, urllib.parse
TOKEN = "tok-123"
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, status, body, ctype="text/html; charset=utf-8", extra=()):
        b = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in extra: self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        if self.path == "/":
            return self.reply(200, "<h1>Home</h1>")
        if self.path == "/items/create":
            return self.reply(200, f'<form><input type="hidden" name="__Token" value="{TOKEN}"></form>',
                              extra=[("Set-Cookie", "session=abc; Path=/")])
        if self.path == "/answer":
            return self.reply(200, '{"answer": %s}' % os.environ.get("ANSWER", "1"), "application/json")
        return self.reply(404, "missing")
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        ok = form.get("__Token") == [TOKEN] and "session=abc" in (self.headers.get("Cookie") or "")
        if self.path == "/items/create" and ok:
            return self.reply(302, "", extra=[("Location", "/items/1")])
        return self.reply(400, "bad token")
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

REQUESTS = """exchanges:
  home:
    request: {method: GET, path: /}
  create:
    request: {method: POST, path: /items/create, form: {Title: Dune}}
    form_from: /items/create
  create-without-token:
    request: {method: POST, path: /items/create, form: {Title: Dune}}
  answer:
    request: {method: GET, path: /answer}
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Record(unittest.TestCase):
    def repo(self, requests=REQUESTS):
        d = pathlib.Path(tempfile.mkdtemp())
        (d / "src").mkdir()
        (d / "src/app.py").write_text(APP)
        (d / ".migration/characterization/requests").mkdir(parents=True)
        (d / ".migration/characterization/requests/items.yaml").write_text(requests)
        (d / ".migration/harness").mkdir(parents=True)
        (d / ".migration/harness/recorder.json").write_text(json.dumps({
            "runner": "ubuntu-latest", "shell": "bash", "build": ["test -f app.py"],
            "start": f"exec {sys.executable} app.py {{port}}", "port": free_port(), "ready": "/", "ready_timeout": 20}))
        return d

    def run_tool(self, d, answer="1"):
        env = dict(os.environ, ANSWER=answer)
        env.pop("GITHUB_ACTIONS", None)
        return subprocess.run([sys.executable, str(TOOL), "--source", "src"], cwd=d, capture_output=True, text=True,
                              env=env, timeout=120)

    def recording(self, d):
        return json.loads((d / ".migration/characterization/items.json").read_text())

    def test_records_each_exchange_with_the_forms_token_and_cookie_and_does_not_follow_redirects(self):
        d = self.repo()
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = self.recording(d)
        self.assertEqual(list(rec), ["home", "create", "create-without-token", "answer"])
        self.assertEqual(rec["create"]["response"]["status"], 302)
        self.assertEqual(rec["create"]["response"]["headers"]["location"], "/items/1")
        self.assertEqual(rec["create"]["form_from"], "/items/create")
        self.assertEqual(rec["create"]["request"]["form"], {"Title": "Dune"})   # as written: the token isn't evidence
        self.assertEqual(rec["create-without-token"]["response"]["status"], 400)
        self.assertEqual(rec["answer"]["response"]["content_type"], "application/json")
        self.assertIn("AFS-RESULT gate=record files=1 added=4 drift=0", r.stdout)

    def test_recordings_are_appended_never_rewritten_and_a_changed_answer_is_drift(self):
        d = self.repo()
        self.run_tool(d)
        before = (d / ".migration/characterization/items.json").read_text()
        r = self.run_tool(d, answer="2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("items.json#answer: the legacy app's answer differs", r.stdout)
        self.assertIn("added=0 drift=1", r.stdout)
        self.assertEqual((d / ".migration/characterization/items.json").read_text(), before)

    def test_a_new_exchange_is_added_and_the_old_ones_pass_the_append_only_check(self):
        d = self.repo()
        self.run_tool(d)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "add", "-A"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "r"], cwd=d,
                       check=True)
        (d / ".migration/characterization/requests/items.yaml").write_text(
            REQUESTS + "  missing:\n    request: {method: GET, path: /nope}\n")
        r = self.run_tool(d)
        self.assertIn("recorded missing", r.stdout)
        self.assertEqual(self.recording(d)["missing"]["response"]["status"], 404)
        c = subprocess.run([sys.executable, str(ROOT / "tools/check_recordings.py"), "--base", "main"], cwd=d,
                           capture_output=True, text=True)
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)

    def test_without_a_recorder_it_says_where_one_comes_from(self):
        d = self.repo()
        (d / ".migration/harness/recorder.json").unlink()
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("source stack pack", r.stderr)

    def test_without_the_source_folder_it_says_so_instead_of_a_traceback(self):
        d = self.repo()
        import shutil
        shutil.rmtree(d / "src")
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no source app at src", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("reason=no-source", r.stdout)

    def test_a_request_without_a_path_is_refused(self):
        d = self.repo("exchanges:\n  bad:\n    request: {method: GET}\n")
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("exchange 'bad' needs request.method and a request.path", r.stderr)

    def test_a_bad_request_file_fails_before_the_legacy_app_is_built_or_started(self):
        """The afs-drill record drill: on the Windows runner the build alone is minutes, so a file that can't be sent
        fails first, with the source folder never touched."""
        import shutil
        d = self.repo("exchanges:\n  bad:\n    request: {method: GET}\n")
        shutil.rmtree(d / "src")                 # nothing to build or start: a check that ran later would say no-source
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("exchange 'bad' needs request.method", r.stderr)
        self.assertIn("invalid=1", r.stdout)
        self.assertNotIn("no source app", r.stderr)


class Recorder(unittest.TestCase):
    def test_the_mvc5_pack_records_on_windows_and_the_profile_overrides_it(self):
        import stack_packs
        profile = {"source": {"stacks": {"backend": ["aspnet-mvc-5"]}},
                   "target": {"stacks": {"backend": ["dotnet-11", "azure-functions-4"]}},
                   "characterization": {"tier": "A", "recorder": {"port": 9090}}}
        packs, _ = stack_packs.select_packs(profile)
        rec = stack_packs.recorder(packs, profile)
        self.assertEqual((rec["runner"], rec["shell"], rec["port"]), ("windows-latest", "pwsh", 9090))
        self.assertIn("iisexpress.exe", rec["start"])
        self.assertNotIn("notes", rec)

    def test_no_pack_and_no_profile_means_no_recorder(self):
        import stack_packs
        profile = {"source": {"stacks": {"backend": ["java-17"]}}, "target": {"stacks": {"backend": ["python-3"]}}}
        packs, _ = stack_packs.select_packs(profile)
        self.assertIsNone(stack_packs.recorder(packs, profile))

    def test_the_workflow_template_runs_on_the_recorders_runner_and_proposes_a_pr(self):
        t = (ROOT / "templates/target/afs-record.yml").read_text()
        self.assertIn("runs-on: {recorder_runner}", t)
        self.assertIn("paths: [.migration/characterization/requests/**]", t)
        self.assertIn("afs-record --source", t)
        self.assertIn("gh pr create", t)
        # M7: a PR opened with the workflow's own token starts no checks; the App's token does
        for name in ("afs-record.yml", "afs-understand.yml"):
            wf = (ROOT / "templates/target" / name).read_text()
            self.assertIn("id: pr-app", wf)
            self.assertIn("GH_TOKEN: ${{{{ steps.pr-app.outputs.token || github.token }}}}", wf)
            self.assertIn("Checks won't start by themselves", wf)


if __name__ == "__main__":
    unittest.main()


class FixedUserAgent(unittest.TestCase):
    """M7: BookCatalog's Index prints the caller's User-Agent; urllib's default names the runner's Python, so the
    read recording drifted when the Windows image moved Python versions."""

    def client(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_record_ua", str(ROOT / "tools/afs-record"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_record_ua", loader))
        sys.path.insert(0, str(ROOT / "tools"))
        loader.exec_module(mod)
        seen = []

        class Resp:
            status, headers = 200, http.client.HTTPMessage()

            def read(self):
                return b"ok"
        c = mod.Client("http://x")
        c.opener = type("O", (), {"open": lambda self, req, timeout=60: (seen.append(req), Resp())[1]})()
        return mod, c, seen

    def test_every_request_carries_the_same_user_agent_unless_it_sets_one(self):
        mod, c, seen = self.client()
        c.send("GET", "/Books")
        c.send("GET", "/Books", headers={"User-Agent": "Mozilla/5.0"})
        self.assertEqual(seen[0].get_header("User-agent"), mod.USER_AGENT)
        self.assertEqual(mod.USER_AGENT, "Python-urllib/3.12")     # what the first recordings were made with
        self.assertEqual(seen[1].get_header("User-agent"), "Mozilla/5.0")
