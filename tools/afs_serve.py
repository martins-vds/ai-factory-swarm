"""Start an app, wait until it answers, stop it with its children (ADR-0104, ADR-0105).

Shared by afs-record (the legacy app, on the runner its source pack names) and the HTTP spec adapter (the target,
in the session or CI). A config is a dict: `shell` (bash, sh, pwsh), `start` (the long-running command; `{port}`
is the port), `port`, `ready` (a path that answers once the app is up), `ready_timeout` (seconds) and `env`.
"""
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request


class ServeError(Exception):
    pass


def shell_argv(shell, command):
    if shell == "pwsh":
        return ["pwsh", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference = 'Stop'; " + command]
    return [posix_shell(shell or "bash"), "-c", command]


def posix_shell(name):
    """On Windows a bare `bash` is System32's WSL launcher, not Git Bash (M7, stand-in run 52446327755): use Git's."""
    if os.name == "nt" and name in ("bash", "sh"):
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", "")):
            git_bash = os.path.join(root, "Git", "bin", f"{name}.exe") if root else ""
            if git_bash and os.path.isfile(git_bash):
                return git_bash
    return name


def fill(command, conf):
    return command.replace("{port}", str(conf.get("port", 8080)))


def run(conf, command, cwd, label):
    cmd = fill(command, conf)
    print(f"{label}: {cmd}", flush=True)
    r = subprocess.run(shell_argv(conf.get("shell"), cmd), cwd=cwd, env={**os.environ, **(conf.get("env") or {})})
    if r.returncode:
        raise ServeError(f"{label} command failed (exit {r.returncode}): {cmd}")


def start(conf, cwd, label="start", quiet=False):
    cmd = fill(conf["start"], conf)
    print(f"{label}: {cmd}", flush=True)
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    if quiet:      # the spec runner's own output stays readable; the app's goes nowhere
        kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return subprocess.Popen(shell_argv(conf.get("shell"), cmd), cwd=cwd,
                            env={**os.environ, **(conf.get("env") or {})}, **kw)


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":       # the shell's children (iisexpress, func) go with it
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()


def base_url(conf):
    return f"http://localhost:{conf.get('port', 8080)}"


def wait_ready(conf, proc, label="ready"):
    url = base_url(conf) + conf["ready"]
    deadline = time.monotonic() + float(conf.get("ready_timeout", 180))
    last = "no answer"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ServeError(f"the start command exited ({proc.returncode}) before GET {conf['ready']} answered")
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        except (urllib.error.URLError, OSError) as e:
            last = str(e)
            time.sleep(1)
            continue
        if status < 500:
            print(f"{label}: GET {conf['ready']} -> {status}", flush=True)
            return
        last = f"status {status}"
        time.sleep(1)
    raise ServeError(f"the app didn't answer GET {conf['ready']} within {conf.get('ready_timeout', 180)}s ({last})")
