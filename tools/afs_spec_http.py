"""The HTTP adapter for afs-spec (ADR-0105): run spec cases against the target as a running HTTP app.

For a stack with no in-process test client (Azure Functions, ASP.NET Core, any app in another language), the spec
runner starts the target the way its serve config says, and sends each case's requests to it over HTTP. The
serve config is `.migration/harness/serve.json`, which bootstrap resolves from the target stack pack's `serve`,
with the profile's `spec.serve` merged over it key by key (so a profile can add just a `reset`):

  start          the long-running command that serves the target; `{port}` is the port
  port, ready, ready_timeout, shell, env    as afs-record's recorder (afs_serve.py)
  build          commands run once before it starts
  reset          a command run before each case, so cases don't share state (e.g. recreate the test database);
                 a case's `given.state` reaches it as AFS_SPEC_STATE and `{state}` (default `default`), so the
                 command can seed a different named state per case (an empty catalog) without a write endpoint
  cwd            the folder the commands run in, from the repo root (default: the repo root)
  commands       named commands a case may run (ADR-0105 amendment, M7 stand-in #279): `{name: command line}`,
                 where `{args}` is the case's arguments, shell-quoted, and `{root}` the repo root. They run in `cwd`
                 with the serve env, so they see the same database as the app. A case names a command; how it runs
                 is the serve config's (the Migrator who builds it fills it in), never the case's

What this adapter can't do, it refuses with the reason, so a case never passes by skipping its setup:
- `given.fixtures`: no side channel into another process; set state up with `given.requests` (ADR-0078),
  `given.commands`, or the serve config's `reset`.
- a command the serve config's `commands` doesn't name.
- `given.clock`: another process's clock can't be fixed per case.
- `given.gateways`: the target's gateway addresses are fixed when it starts.

`given.commands` run in order after `reset` and before `given.requests`; each must exit 0. `when.command` answers
with its exit status as `status` and its stdout as `text` (and `json`, when it parses as JSON); stderr is kept apart.
A command that runs longer than the serve config's `command_timeout` (default 300 seconds) fails the case.

Without `reset`, cases share the app's state in the order they run; the runner says so once.

With `afs-spec run --exchanges FILE` (or $AFS_SPEC_EXCHANGES, set by afs-acceptance for its spec steps) every
request a case sends, setup and action, is written with its response; credential headers are masked.
"""
import contextlib
import http.cookiejar
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

try:  # re-run under the pinned venv if this Python lacks this tool's modules (afs_python.py, beside it)
    __import__("sys").path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
    import afs_python
    afs_python.ensure("yaml")
except ImportError:
    pass
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import afs_serve  # noqa: E402
from afs_spec_django import send_setup_requests  # noqa: E402  (ADR-0078: the same rule for setup requests)

UNSUPPORTED_GIVEN = {
    "fixtures": "the HTTP adapter has no side channel into the target: set the state up with given.requests, or "
                "the serve config's reset",
    "clock": "the HTTP adapter can't fix a running app's clock per case",
    "gateways": "the HTTP adapter can't repoint a running app's gateways per case",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Header values a recorded exchange never keeps: credentials and session cookies (the evidence branch is readable).
SECRET_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-functions-key", "x-api-key"}


SECRET_PARAMS = {"code"}    # a Functions key in the query string


def masked(headers):
    return {k: ("***" if k.lower() in SECRET_HEADERS else v) for k, v in headers.items()}


def masked_path(path):
    base, sep, query = path.partition("?")
    if not sep:
        return path
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return base + "?" + urllib.parse.urlencode([(k, "***" if k.lower() in SECRET_PARAMS else v) for k, v in pairs])


def serve_config(root=".", profile=".migration/profile.yaml"):
    """The serve config: the target pack's `serve` (bootstrap's .migration/harness/serve.json), with the profile's
    spec.serve merged over it key by key. So a profile adds only what the pack can't know, such as the `reset` its
    Migrator builds, and keeps the pack's proven start command (M7, BCR-102). `start` and `ready` are required in
    the result."""
    root = pathlib.Path(root)
    try:
        doc = yaml.safe_load((root / profile).read_text(encoding="utf-8")) or {}
    except OSError:
        doc = {}
    conf = {}
    resolved = root / ".migration/harness/serve.json"
    if resolved.is_file():
        conf.update(json.loads(resolved.read_text(encoding="utf-8")))
    conf.update((doc.get("spec") or {}).get("serve") or {})
    missing = [k for k in ("start", "ready") if not conf.get(k)]
    if not conf or missing:
        raise RuntimeError("afs-spec http adapter: no serve config with " + " and ".join(missing or ["start", "ready"])
                           + ": use a target stack pack with a `serve` block, or set the profile's spec.serve "
                           "(ADR-0105); the profile's keys go over the pack's")
    return conf


class HttpAdapter:
    def __init__(self, root=".", gateways=None, conf=None):
        self.root = pathlib.Path(root).resolve()
        self.conf = conf
        self.proc = None
        self.client = None
        self.exchanges = None      # a list when afs-spec records exchanges (--exchanges): each request and response
        self.case_id = None
        self.phase = None

    def setup(self):
        self.conf = self.conf or serve_config(self.root)
        cwd = self.root / (self.conf.get("cwd") or ".")
        for cmd in self.conf.get("build") or []:
            afs_serve.run(self.conf, cmd, cwd, "afs-spec http: build")
        self.proc = afs_serve.start(self.conf, cwd, "afs-spec http: start", quiet=True)
        afs_serve.wait_ready(self.conf, self.proc, "afs-spec http: ready")
        if not self.conf.get("reset"):
            print("afs-spec http: no reset in the serve config; cases share the app's state in the order they run",
                  flush=True)

    def teardown(self):
        afs_serve.stop(self.proc)

    @contextlib.contextmanager
    def case(self, given):
        for key, why in UNSUPPORTED_GIVEN.items():
            if given.get(key):
                raise RuntimeError(f"given.{key}: {why}")
        state = given.get("state") or "default"
        if given.get("state") and not self.conf.get("reset"):
            raise RuntimeError(f"given.state {state!r}: the serve config has no `reset` to seed it with")
        if self.conf.get("reset"):
            conf = dict(self.conf, env={**(self.conf.get("env") or {}), "AFS_SPEC_STATE": state})
            afs_serve.run(conf, self.conf["reset"].replace("{state}", state),
                          self.root / (self.conf.get("cwd") or "."), f"afs-spec http: reset ({state})")
        jar = http.cookiejar.CookieJar()     # each case starts as a new browser would
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect)
        # set before the commands: they are this case's setup, and the phase was still the last case's `when`
        # (WSL on stand-in #312: a case's given loads were journalled as `phase: "when"`)
        self.phase = "setup"
        for cmd in given.get("commands") or []:
            r = self._command(cmd)
            if r["status"] != 0:
                raise RuntimeError(f"given.commands: {cmd['name']} exited {r['status']}: "
                                   f"{(r['stderr'] or r['text'])[-500:]}")
        send_setup_requests(given, self._http)
        self.phase = "when"
        yield

    def act(self, when):
        result = self._http(when["http"]) if "http" in when else self._command(when["command"])
        result["sent"] = []
        return result

    def _command(self, c):
        import shlex
        import subprocess
        import os
        template = (self.conf.get("commands") or {}).get(c["name"])
        if not template:
            raise RuntimeError(f"command {c['name']!r}: the serve config's `commands` doesn't name it (give "
                               f"spec.serve.commands.{c['name']} in the profile; the Migrator who builds it does)")
        # pwsh's single quotes escape a quote by doubling it; POSIX shells need shlex's form (WSL on #498)
        quote = (lambda a: "'" + a.replace("'", "''") + "'") if self.conf.get("shell") == "pwsh" else shlex.quote
        line = (afs_serve.fill(template, self.conf).replace("{root}", str(self.root))
                .replace("{args}", " ".join(quote(str(a)) for a in c.get("args") or [])))
        limit = int(self.conf.get("command_timeout") or 300)
        print(f"afs-spec http: command {c['name']}: {line}", flush=True)
        # its own process group, so a timeout ends the whole tree: killing only the shell left a `dotnet run` child
        # holding the test database (WSL on #498)
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(afs_serve.shell_argv(self.conf.get("shell"), line),
                                cwd=self.root / (self.conf.get("cwd") or "."),
                                env={**os.environ, **(self.conf.get("env") or {})}, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, **kw)
        try:
            out, err = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            # a loader blocked on a cold database or a lock must not hang the whole spec run (WSL on #498)
            afs_serve.stop(proc)
            raise RuntimeError(f"command {c['name']!r} timed out after {limit}s (serve config command_timeout)")
        r = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
        try:
            body = json.loads(r.stdout)
        except ValueError:
            body = None
        if self.exchanges is not None:
            self.exchanges.append({"case": self.case_id, "phase": self.phase,
                                   "command": {"name": c["name"], "args": [str(a) for a in c.get("args") or []]},
                                   "result": {"status": r.returncode, "stdout": (r.stdout or "")[-4000:],
                                              "stderr": (r.stderr or "")[-4000:]}})
        # `text` is the command's answer, stdout; its logging on stderr is kept apart (WSL on #498)
        return {"status": r.returncode, "text": r.stdout or "", "stderr": r.stderr or "", "json": body, "headers": {}}

    def _http(self, h):
        headers = dict(h.get("headers") or {})
        if h.get("htmx"):
            headers["HX-Request"] = "true"
        path, data = h["path"], None
        method = h["method"].upper()
        if "body" in h:                  # a raw body, sent as written (M7: #89's malformed JSON)
            data = str(h["body"]).encode()
            headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        elif "json" in h:
            data = json.dumps(h["json"]).encode()
            headers.setdefault("Content-Type", "application/json")
        elif h.get("form"):
            encoded = urllib.parse.urlencode(h["form"], doseq=True)
            if method in ("GET", "HEAD"):
                path += ("&" if "?" in path else "?") + encoded
            else:
                data = encoded.encode()
                headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        req = urllib.request.Request(afs_serve.base_url(self.conf) + path, data=data, method=method, headers=headers)
        try:
            resp = self.client.open(req, timeout=60)
        except urllib.error.HTTPError as e:
            resp = e
        raw = resp.read()
        text = raw.decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
        heads = {k.lower(): v for k, v in resp.headers.items()}
        body = None
        if "json" in heads.get("content-type", ""):
            try:
                body = json.loads(text)
            except ValueError:
                body = None
        result = {"status": getattr(resp, "status", None) or resp.code, "text": text, "json": body, "headers": heads}
        if self.exchanges is not None:
            self.exchanges.append({
                "case": self.case_id, "phase": self.phase,
                "request": {"method": method, "path": masked_path(path), "headers": masked(headers),
                            "body": data.decode(errors="replace") if data is not None else None},
                "response": {"status": result["status"], "headers": masked(heads), "body": text}})
        return result
