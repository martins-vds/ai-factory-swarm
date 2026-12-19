"""tools/afs_sockets.py: test services reached through socket files from Copilot CLI's sandbox (ADR-0087)."""
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import afs_sockets  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Upstream:
    """A stand-in database: greets, then echoes."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            c.sendall(b"hello\n")
            data = c.recv(100)
            c.sendall(b"echo:" + data)
            c.close()


class ChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())

    def relay(self, path, port):
        t = threading.Thread(target=afs_sockets.relay, args=([(str(path), "127.0.0.1", port)],), daemon=True)
        t.start()
        for _ in range(100):
            if path.exists():
                return
            threading.Event().wait(0.02)
        self.fail("relay didn't create its socket")

    def roundtrip(self, port):
        with socket.create_connection(("127.0.0.1", port), 5) as c:
            greeting = c.recv(100)
            c.sendall(b"ping")
            return greeting + c.recv(100)

    def test_tcp_inside_reaches_the_service_through_the_socket(self):
        up = Upstream()
        sock = self.tmp / "s/db-5432.sock"
        self.relay(sock, up.port)
        port = free_port()
        with afs_sockets.Bridge([("127.0.0.1", port, str(sock))]) as b:
            self.assertEqual(b.skipped, [])
            self.assertEqual(self.roundtrip(port), b"hello\necho:ping")
            self.assertEqual(self.roundtrip(port), b"hello\necho:ping", "every connection, not just the first")

    def test_a_session_folder_longer_than_a_socket_path_allows_still_works(self):
        up = Upstream()
        deep = self.tmp / ("x" * 60) / ("y" * 60) / "s"
        sock = deep / "db-5432.sock"
        self.assertGreater(len(str(sock)), 108)
        self.relay(sock, up.port)
        port = free_port()
        with afs_sockets.Bridge([("127.0.0.1", port, str(sock))]):
            self.assertEqual(self.roundtrip(port), b"hello\necho:ping")
        self.assertEqual(afs_sockets.reachable(str(sock), wait=0.3), "healthy")

    def test_reachable_tells_a_live_service_from_a_down_one(self):
        up = Upstream()
        live, dead = self.tmp / "live.sock", self.tmp / "dead.sock"
        self.relay(live, up.port)
        self.relay(dead, free_port())            # nothing listens there
        self.assertEqual(afs_sockets.reachable(str(live)), "healthy")
        self.assertIn("down", afs_sockets.reachable(str(dead)))
        self.assertIn("no socket", afs_sockets.reachable(str(self.tmp / "missing.sock")))

    def test_a_port_an_outer_bridge_holds_is_skipped(self):
        port = free_port()
        with afs_sockets.Bridge([("127.0.0.1", port, "/x.sock")]):
            with afs_sockets.Bridge([("127.0.0.1", port, "/x.sock")]) as inner:
                self.assertEqual(inner.skipped, [f"127.0.0.1:{port}"])

    def test_the_mapping_round_trips_and_bad_entries_are_refused(self):
        entries = [("127.0.0.1", 5432, "/a/db-5432.sock"), ("127.0.0.1", 6379, "/a/cache-6379.sock")]
        self.assertEqual(afs_sockets.parse(afs_sockets.render(entries)), entries)
        for bad in ("5432=/a.sock", "127.0.0.1:x=/a.sock", "127.0.0.1:5432"):
            with self.assertRaises(ValueError):
                afs_sockets.parse(bad)


class ConsumersTest(unittest.TestCase):
    """afs-run listens around its command; afs-services check reads the sockets."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.up = Upstream()
        self.sock = self.tmp / "s/db-5432.sock"
        threading.Thread(target=afs_sockets.relay, args=([(str(self.sock), "127.0.0.1", self.up.port)],),
                         daemon=True).start()
        for _ in range(100):
            if self.sock.exists():
                break
            threading.Event().wait(0.02)

    def test_afs_run_gives_its_command_the_services_on_their_loopback_ports(self):
        port = free_port()
        probe = ("import socket; c = socket.create_connection(('127.0.0.1', %d), 5); g = c.recv(100); "
                 "c.sendall(b'ping'); print((g + c.recv(100)).decode().replace(chr(10), ' '))" % port)
        env = {**os.environ, "AFS_SERVICES_SOCKETS": f"127.0.0.1:{port}={self.sock}"}
        r = subprocess.run([sys.executable, str(ROOT / "tools/afs-run"), "--runs-dir", str(self.tmp / "runs"),
                            "--journal-dir", "off", "--", sys.executable, "-c", probe],
                           cwd=self.tmp, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = next((self.tmp / "runs/adhoc").glob("*.log")).read_text()
        self.assertIn("hello echo:ping", log)

    def test_afs_services_check_reads_the_sockets(self):
        (self.tmp / ".migration").mkdir()
        (self.tmp / ".migration/profile.yaml").write_text(
            "services:\n  compose: compose.yaml\n  test: [db]\n  env: {}\n")
        (self.tmp / "compose.yaml").write_text("services: {}\n")
        env = {**os.environ, "AFS_SERVICES_SOCKETS": f"127.0.0.1:5432={self.sock}"}
        ok = subprocess.run([sys.executable, str(ROOT / "tools/afs-services"), "check"], cwd=self.tmp, env=env,
                            capture_output=True, text=True, timeout=60)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("through the session's sockets", ok.stdout)
        env["AFS_SERVICES_SOCKETS"] = f"127.0.0.1:5432={self.tmp / 's/db-9.sock'}"
        down = subprocess.run([sys.executable, str(ROOT / "tools/afs-services"), "check"], cwd=self.tmp, env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(down.returncode, 1)
        self.assertIn("db:", down.stderr)


if __name__ == "__main__":
    unittest.main()
