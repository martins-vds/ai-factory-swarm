"""Test services for a sandboxed local session, through socket files (ADR-0087).

Copilot CLI's sandbox on Linux reaches no TCP port on the machine, loopback, WSL's address or a container's,
and ends every process a command started when that command finishes. It does reach a Unix socket file in the
session's folder. So:

  outside the sandbox  `relay`   one socket file per service port -> the container's address:port
                                 (afs-session-setup starts it; `down` stops it)
  inside the sandbox   `bridge`  127.0.0.1:<published port> -> the socket file, for as long as one command runs
                                 (afs-run holds it around each gate command; afs-services check reads the files)

AFS_SERVICES_SOCKETS carries the mapping: space-separated `127.0.0.1:<port>=<socket path>`.
"""
import contextlib
import os
import socket
import threading

ENV = "AFS_SERVICES_SOCKETS"
UPSTREAM_TIMEOUT = 3    # below reachable()'s wait, so a service that doesn't answer reads as down
MAX_PATH = 100          # sun_path holds 108 bytes on Linux; a session folder's path can be longer


def parse(spec):
    """`127.0.0.1:5432=/x/db-5432.sock ...` -> [(host, port, path)]"""
    out = []
    for item in (spec or "").split():
        addr, sep, path = item.partition("=")
        host, _, port = addr.rpartition(":")
        if not sep or not host or not port.isdigit() or not path:
            raise ValueError(f"{ENV}: bad entry {item!r}; want host:port=socket-path")
        out.append((host, int(port), path))
    return out


def render(entries):
    return " ".join(f"{host}:{port}={path}" for host, port, path in entries)


@contextlib.contextmanager
def short(path):
    """A name for `path` that fits sun_path: the path itself, or /proc/self/fd/<dir fd>/<name>."""
    if len(os.fsencode(path)) <= MAX_PATH:
        yield path
        return
    fd = os.open(os.path.dirname(os.path.abspath(path)) or ".", os.O_RDONLY)
    try:
        yield f"/proc/self/fd/{fd}/{os.path.basename(path)}"
    finally:
        os.close(fd)


def unix_connect(path, timeout=None):
    s = socket.socket(socket.AF_UNIX)
    if timeout is not None:
        s.settimeout(timeout)
    with short(path) as name:
        s.connect(name)
    s.settimeout(None)
    return s


def _pump(src, dst):
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (dst, src):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                s.close()


def _join(a, b):
    threading.Thread(target=_pump, args=(a, b), daemon=True).start()
    threading.Thread(target=_pump, args=(b, a), daemon=True).start()


def _accept_loop(server, connect):
    while True:
        try:
            client, _ = server.accept()
        except OSError:
            return
        try:
            upstream = connect()
        except OSError:
            client.close()          # the service is down: the client sees the connection closed
            continue
        _join(client, upstream)


def relay(targets):
    """Outside the sandbox: serve each socket file, forwarding to (host, port). targets: [(path, host, port)].
    Runs until killed."""
    servers = []
    for path, host, port in targets:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        s = socket.socket(socket.AF_UNIX)
        with short(path) as name:
            s.bind(name)
        s.listen(64)
        servers.append(s)
        threading.Thread(target=_accept_loop, args=(s, lambda h=host, p=port: socket.create_connection((h, p), UPSTREAM_TIMEOUT)),
                         daemon=True).start()
    threading.Event().wait()


class Bridge:
    """Inside the sandbox: listen on each host:port and forward to its socket file, until closed.
    A port already taken (an outer afs-run already bridges it) is skipped."""

    def __init__(self, entries):
        self.servers, self.skipped = [], []
        for host, port, path in entries:
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
            except OSError:
                s.close()
                self.skipped.append(f"{host}:{port}")
                continue
            s.listen(64)
            self.servers.append(s)
            threading.Thread(target=_accept_loop, args=(s, lambda p=path: unix_connect(p, 10)), daemon=True).start()

    def close(self):
        for s in self.servers:
            with contextlib.suppress(OSError):
                s.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def bridge_from_env(env=None):
    spec = (env if env is not None else os.environ).get(ENV)
    return Bridge(parse(spec)) if spec else None


def reachable(path, wait=4.0):
    """True when the socket answers and the relay behind it reached its service: the relay closes the
    connection at once when the service is down; a live service waits for the client to speak."""
    try:
        s = unix_connect(path, timeout=5)
    except OSError as e:
        return f"no socket at {path} ({e})"
    try:
        s.settimeout(wait)
        try:
            # a service that speaks first is up; an empty read is the relay closing on a service that's down
            return "healthy" if s.recv(1) else "down: the relay could not reach the service"
        except socket.timeout:
            return "healthy"
        except OSError as e:
            return f"closed ({e})"
    finally:
        s.close()
