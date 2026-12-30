"""cs_spec_mutation: C# mutants killed by the customer spec alone (ADR-0063 amendment)."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cs_spec_mutation as m  # noqa: E402

SRC = b'''using System;
public class Books {
    [Function("GetBook")]
    public object Get([HttpTrigger(AuthorizationLevel.Function, "get", Route = "books/{id:int}")] object req, int id) {
        if (id <= 0 || !Exists(id)) return NotFound();
        var label = "Book " + id;
        return Ok(id == 1 ? "first" : $"book {id}", true);
    }
}
'''


class MutantsTest(unittest.TestCase):
    def test_operators_literals_and_negation_are_mutated_but_not_wiring_or_concatenation(self):
        found = m.mutants(SRC)
        made = [(x[4], x[5], x[2].decode()) for x in found]
        self.assertIn(("Relational", "<=", ">"), made)
        self.assertIn(("Logical", "||", "&&"), made)
        self.assertIn(("Negation", "!Exists(id)", "Exists(id)"), made)
        self.assertIn(("Equality", "==", "!="), made)
        self.assertIn(("Boolean", "true", "false"), made)
        self.assertIn(("String", '"first"', '""'), made)
        originals = {x[5] for x in found}
        self.assertNotIn('"GetBook"', originals, "a function name in an attribute is wiring, not behaviour")
        self.assertNotIn('"get"', originals)
        self.assertNotIn('"books/{id:int}"', originals)
        self.assertFalse(any(x[4] == "Arithmetic" for x in found), '"Book " + id is a concatenation')

    def test_sampling_is_even_and_fixed(self):
        items = list(range(100))
        self.assertEqual(m.sample(items, 4), [0, 25, 50, 75])
        self.assertEqual(m.sample(items, 4), m.sample(items, 4))
        self.assertEqual(m.sample(items[:3], 4), [0, 1, 2])

    def test_a_spec_run_is_classified_by_its_result_line(self):
        self.assertEqual(m.classify(1, "AFS-RESULT gate=spec cases=71 failed=2 pending=0"), "killed")
        self.assertEqual(m.classify(0, "AFS-RESULT gate=spec cases=71 failed=0 pending=0"), "survived")
        self.assertEqual(m.classify(1, "error CS1002: ; expected"), "skipped", "no spec result: a compile error")


class RunTest(unittest.TestCase):
    def test_each_mutant_runs_the_spec_and_the_file_is_restored(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d, "Books.cs")
            f.write_bytes(SRC)
            # a fake spec: it fails (kills) only when the `<=` guard was changed, and can't "build" a negation removal
            fake = pathlib.Path(d, "spec.py")
            fake.write_text(
                "import sys,pathlib\n"
                f"t=pathlib.Path({str(f)!r}).read_text()\n"
                "if 'id > 0' in t: print('AFS-RESULT gate=spec cases=3 failed=1'); sys.exit(1)\n"
                "if '|| Exists(id)' in t: print('error CS0000: build failed'); sys.exit(1)\n"
                "print('AFS-RESULT gate=spec cases=3 failed=0')\n")
            import io
            killed, survived, skipped, locations, diffs = m.run([str(f)], [sys.executable, str(fake)], max_mutants=0,
                                                                out=io.StringIO())
            self.assertEqual(f.read_bytes(), SRC, "restored after every mutant")
            self.assertEqual((killed, skipped), (1, 1))
            self.assertEqual(survived, len(m.mutants(SRC)) - 2)
            self.assertTrue(all(loc.startswith(str(f)) for loc in locations))
            self.assertTrue(any("- " in diffs[loc] and "+ " in diffs[loc] for loc in locations))


class TimeoutTest(unittest.TestCase):
    """WSL review of #420: a timed-out spec run left its host (own session) on the port, and the next mutant's run
    could answer from the previous mutant's code."""

    def test_a_timed_out_run_takes_its_host_with_it(self):
        import os
        import socket
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            with socket.socket() as sk:
                sk.bind(("127.0.0.1", 0))
                port = sk.getsockname()[1]
            # like afs-spec: start a "host" in its own session on the port, then hang; no TERM handler at all,
            # so only the port sweep can stop the host
            fake = pathlib.Path(d, "spec.py")
            fake.write_text(
                "import subprocess,sys,time\n"
                f"subprocess.Popen([sys.executable,'-m','http.server','{port}','--bind','127.0.0.1'],"
                "start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                "time.sleep(600)\n")
            t0 = __import__("time").time()
            from unittest import mock
            with mock.patch.object(m, "_has", return_value=False):      # the /proc path too (a runner without fuser)
                code, _ = m.spec_run([sys.executable, str(fake)], dict(os.environ), timeout=3, port=port)
            self.assertIsNone(code, "timed out")
            self.assertTrue(m.port_free(port, wait=1), "the host on the port is gone before the next mutant")
            self.assertLess(__import__("time").time() - t0, 60)

    def test_a_run_over_the_sessions_budget_is_not_started(self):
        """M7 stand-in #315: a slice Auditor's session started a ~380-minute run and ran out of time."""
        import io
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d, "Books.cs")
            f.write_bytes(SRC)
            fake = pathlib.Path(d, "spec.py")
            fake.write_text("import time; time.sleep(1.2); print('AFS-RESULT gate=spec cases=3 failed=0')\n")
            with self.assertRaises(m.SpecError) as caught:
                m.run([str(f)], [sys.executable, str(fake)], max_mutants=0, out=io.StringIO(), budget_minutes=0.01)
            self.assertEqual(caught.exception.kind, "over-budget")
            self.assertIn("afs-spec-mutation.yml", str(caught.exception))
            self.assertEqual(f.read_bytes(), SRC, "no mutant was written")

    def test_an_unmutated_spec_that_fails_stops_the_run(self):
        import io
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d, "Books.cs")
            f.write_bytes(SRC)
            fake = pathlib.Path(d, "spec.py")
            fake.write_text("print('AFS-RESULT gate=spec cases=3 failed=1'); raise SystemExit(1)\n")
            with self.assertRaises(m.SpecError) as caught:
                m.run([str(f)], [sys.executable, str(fake)], out=io.StringIO())
            self.assertEqual(caught.exception.kind, "baseline")

    def test_a_host_listening_only_on_ipv6_is_seen(self):
        import socket
        try:
            srv = socket.socket(socket.AF_INET6)
            srv.bind(("::1", 0))
        except OSError:
            self.skipTest("no IPv6 loopback here")
        with srv:
            srv.listen()
            self.assertFalse(m.port_free(srv.getsockname()[1], wait=1))

    def test_an_interrupted_runs_file_is_restored_first(self):
        import io
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d, "Books.cs")
            f.write_bytes(b"mutated")
            pathlib.Path(f"{f}{m.MARK}").write_bytes(SRC)
            fake = pathlib.Path(d, "spec.py")
            fake.write_text("print('AFS-RESULT gate=spec cases=1 failed=1'); raise SystemExit(1)\n")
            with self.assertRaises(m.SpecError):
                m.run([str(f)], [sys.executable, str(fake)], out=io.StringIO())
            self.assertEqual(f.read_bytes(), SRC)
            self.assertFalse(pathlib.Path(f"{f}{m.MARK}").exists())

    def test_a_long_concatenation_is_left_alone(self):
        found = m.mutants(b'class A { string F(int b, int c) => "a" + b + c; }')
        self.assertFalse(any(x[4] == "Arithmetic" for x in found), '("a" + b) + c is still a concatenation')


class IgnoreTest(unittest.TestCase):
    def test_bootstrap_ignores_the_spec_mutation_backup(self):
        """A crashed run's `<file>.afs-spec-mutation` original must never be committed (WSL, #420 nit)."""
        src = (pathlib.Path(__file__).resolve().parents[1] / "tools/bootstrap.py").read_text()
        self.assertIn('"*.afs-spec-mutation"', src)
