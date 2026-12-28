"""afs-test-health (test-trust plan, step 0.1): mocks, internals and coupling, counted the same way on every target."""
import importlib.machinery
import importlib.util
import pathlib
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("afs_test_health", str(ROOT / "tools/afs-test-health"))
spec = importlib.util.spec_from_loader("afs_test_health", loader)
th = importlib.util.module_from_spec(spec)
loader.exec_module(th)


class ScanTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._d.name)
        (self.root / "src/shop/billing").mkdir(parents=True)
        (self.root / "tests/characterization").mkdir(parents=True)

    def tearDown(self):
        self._d.cleanup()

    def scan(self, code):
        path = self.root / "tests/test_x.py"
        path.write_text(textwrap.dedent(code))
        return th.scan_file(path, th.own_packages(self.root, "src"))

    def test_own_code_patches_are_told_from_boundaries(self):
        counts, findings = self.scan("""
            from unittest import mock
            from shop.billing import service
            def test_a(monkeypatch):
                monkeypatch.setattr("django.utils.timezone.localdate", lambda: 1)       # boundary: clock
                monkeypatch.setattr(service, "sleep", lambda s: None)                   # boundary: sleeping
                monkeypatch.setattr(service, "charge_customer", lambda: 1)              # own code
                with mock.patch("shop.billing.gateway._open"):                          # boundary: adapter
                    pass
                with mock.patch.object(service.Repo, "save"):                           # own code
                    pass
        """)
        self.assertEqual((counts["patch_own"], counts["patch_boundary"]), (2, 3))
        self.assertEqual(sorted(w for _, k, w in findings if k == "own-code patch"),
                         ["shop.billing.service.Repo.save", "shop.billing.service.charge_customer"])

    def test_private_access_skips_the_tests_own_doubles_and_framework_names(self):
        counts, findings = self.scan("""
            from shop.billing.service import _round, total
            class FakeRepo:
                def __init__(self):
                    self._rows = []
            def test_b(order):
                assert order._meta.label
                assert total._cache == {}
                assert _round(1.005) == 1.0
        """)
        self.assertEqual(counts["private_access"], 2)
        self.assertEqual(sorted(w for _, k, w in findings), ["shop.billing.service._round", "total._cache"])

    def test_interaction_assertions_and_entry_points_are_counted(self):
        counts, _ = self.scan("""
            def test_c(client, notifier):
                client.post("/orders/", {})
                notifier.send.assert_called_once_with("x")
                assert notifier.send.call_count == 1
        """)
        self.assertEqual(counts["interaction_asserts"], 2)
        self.assertEqual(counts["public_entry_files"], 1)
        self.assertEqual(counts["tests"], 1)

    def test_characterization_tests_are_left_out(self):
        (self.root / "tests/characterization/test_golden.py").write_text("def test_g(m):\n    m._x\n")
        (self.root / "tests/test_y.py").write_text("def test_y():\n    pass\n")
        rep = th.report(self.root)
        self.assertEqual(rep["totals"]["files"], 1)
        self.assertEqual(rep["totals"].get("private_access", 0), 0)


class CouplingTest(unittest.TestCase):
    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.root, check=True,
                       capture_output=True)

    def commit(self, files, msg):
        for name, text in files.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", ".")
        self.git("commit", "-qm", msg)

    def test_a_production_change_that_edits_an_existing_test_counts(self):
        with tempfile.TemporaryDirectory() as d:
            self.root = pathlib.Path(d)
            self.git("init", "-q", "-b", "main")
            self.commit({"src/a.py": "A = 1\n", "tests/test_a.py": "def test_a(): pass\n"}, "new code, new test")
            self.commit({"src/a.py": "A = 2\n", "tests/test_a.py": "def test_a(): assert 1\n"}, "edits a test")
            self.commit({"src/a.py": "A = 3\n"}, "refactor, tests untouched")
            self.commit({"tests/characterization/test_g.py": "x\n", "src/b.py": "B = 1\n"}, "new file")
            got = th.coupling(self.root, "src", "tests")
        self.assertEqual((got["production_commits"], got["modified_existing_tests"]), (4, 1))
        self.assertEqual(got["ratio"], 0.25)


if __name__ == "__main__":
    unittest.main()


class CheckTest(unittest.TestCase):
    """Phase 3 (ADR-0064): the coupling guard looks only at the lines a branch added to its tests."""

    OLD = """\
        from shop.billing import service
        def test_old(monkeypatch):
            monkeypatch.setattr(service, "charge_customer", lambda: 1)   # written before the guard: never blamed
        """

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._d.name)
        (self.root / "src/shop/billing").mkdir(parents=True)
        (self.root / "src/shop/billing/service.py").write_text("def charge_customer():\n    return 1\n")
        (self.root / "tests").mkdir()
        (self.root / "tests/test_old.py").write_text(textwrap.dedent(self.OLD))
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"],
                    ["checkout", "-q", "-b", "work"]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True, capture_output=True)

    def tearDown(self):
        self._d.cleanup()

    def test_only_added_lines_count_and_boundaries_and_allowed_lines_pass(self):
        old = self.root / "tests/test_old.py"
        old.write_text(old.read_text() + textwrap.dedent("""\
            def test_new(monkeypatch):
                monkeypatch.setattr(service, "_round", lambda x: x)
            """))
        (self.root / "tests/test_new.py").write_text(textwrap.dedent("""\
            from unittest import mock
            from shop.billing import service
            def test_a():
                with mock.patch("shop.billing.service.charge_customer") as charge:
                    service.pay()
                charge.assert_called_once_with(10)
                assert service._cache == {}
                gateway = mock.Mock()
                gateway.charge.assert_called_once_with(10)                 # what leaves the system: behaviour
                with mock.patch("shop.billing.service.audit"):  # afs: allow-mock audit log writes to disk
                    pass
                with mock.patch("shop.billing.service.notify"):  # afs: allow-mock
                    pass
            """))                                              # untracked: every line is new
        ref, found = th.check(self.root, "tests", "src", base="main")
        self.assertEqual(ref, "main")
        got = [(f["file"], f["line"], f["kind"]) for f in found]
        self.assertEqual(got, [
            ("tests/test_new.py", 4, "own-code patch"),
            ("tests/test_new.py", 6, "interaction assertion"),
            ("tests/test_new.py", 7, "private access"),
            ("tests/test_new.py", 12, "own-code patch"),         # allow-mock needs a reason
            ("tests/test_old.py", 5, "own-code patch")])     # line 3's older patch isn't this branch's
        self.assertIn("public entry point", found[0]["hint"])

    def test_report_mode_exits_0_and_block_mode_exits_1(self):
        import contextlib
        import io
        (self.root / "tests/test_new.py").write_text("from shop.billing import service\n"
                                                     "def test_a():\n    assert service._cache == {}\n")
        argv = ["--check", "--root", str(self.root), "--base", "main"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(th.main(argv), 0)
        self.assertIn("tests/test_new.py:3: private access: service._cache", out.getvalue())
        self.assertIn("AFS-RESULT gate=test-health-check files=1 findings=1 mode=report base=main", out.getvalue())
        (self.root / ".migration").mkdir()
        (self.root / ".migration/profile.yaml").write_text("test_health:\n  block: true\n")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(th.main(argv), 1)
        self.assertIn("mode=block", out.getvalue())


class CSharpCheckTest(unittest.TestCase):
    """M7: on a .NET target the AST scan saw no test file, so the guard always passed. C# lines are read too."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._d.name)
        (self.root / "src/Shop").mkdir(parents=True)
        (self.root / "src/Shop/Billing.cs").write_text(
            "namespace Shop;\npublic sealed class Billing { }\npublic interface IGateway { }\n"
            "public record Invoice(int Id);\n")
        (self.root / "tests/Shop.Tests").mkdir(parents=True)
        (self.root / "tests/Shop.Tests/OldTests.cs").write_text("var b = new Mock<Billing>();\n")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True, capture_output=True)

    def tearDown(self):
        self._d.cleanup()

    def test_own_class_mocks_private_reflection_and_verify_are_found_on_added_lines(self):
        (self.root / "tests/Shop.Tests/BillingTests.cs").write_text(textwrap.dedent("""\
            public class BillingTests
            {
                [Fact]
                public void Pays()
                {
                    var billing = new Moq.Mock<Shop.Billing>();
                    var gateway = new Mock<IGateway>();
                    var clock = Substitute.For<TimeProvider>();
                    var m = typeof(Billing).GetMethod("Round", BindingFlags.NonPublic | BindingFlags.Instance);
                    gateway.Verify(g => g.ToString(), Times.Once());
                    var url = "https://example.test/x.Verify(";   // .Verify( in a comment
                    var inv = Mock.Of<Invoice>(); // afs: allow-mock an invoice built by hand is a value
                    var b2 = A.Fake<Billing>(); // afs: allow-mock
                }
            }
            """))
        (self.root / "tests/Shop.Tests/obj").mkdir()
        (self.root / "tests/Shop.Tests/obj/Generated.cs").write_text("var x = new Mock<Billing>();\n")
        ref, found = th.check(self.root, "tests", "src", base="main")
        got = [(f["file"].rsplit("/", 1)[1], f["line"], f["kind"]) for f in found]
        self.assertEqual(got, [
            ("BillingTests.cs", 6, "own-code patch"),         # a class under src
            ("BillingTests.cs", 9, "private access"),
            ("BillingTests.cs", 10, "interaction assertion"),
            ("BillingTests.cs", 13, "own-code patch")])        # allow-mock needs a reason
        # not: the interface (a port), TimeProvider (a boundary), the string, the reasoned allow, obj/, OldTests.cs

    def test_the_message_names_the_c_sharp_comment(self):
        import contextlib
        import io
        (self.root / "tests/Shop.Tests/NewTests.cs").write_text("var b = new Mock<Billing>();\n")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(th.main(["--check", "--root", str(self.root), "--base", "main"]), 0)
        self.assertIn("`// afs: allow-mock <why>`", out.getvalue())
        self.assertIn("files=1 findings=1 mode=report", out.getvalue())


class BrowserTest(unittest.TestCase):
    """ADR-0065: the two LL-03 browser failures of eval step 2.4, as the guard sees them."""

    def scan(self, code):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "test_b.py"
            path.write_text(textwrap.dedent(code))
            return th.scan_file(path, set())

    def test_reads_asserted_right_after_a_click_and_capitalised_headers_are_found(self):
        counts, findings = self.scan("""
            from playwright.sync_api import sync_playwright, expect
            def test_pay(page, live_server):
                page.get_by_role('button', name='Pay late fee').click()
                assert page.get_by_role('alert').inner_text().strip() == 'payment gateway unavailable'   # 2297
                assert payment.value.request.headers.get('HX-Request') == 'true'                       # 2299
                assert page.get_by_role('heading').is_visible()
                expect(page.get_by_role('alert')).to_have_text('declined')                             # waits
                assert response.headers.get('hx-request') == 'true'                                    # lowercase
                assert response.headers['Content-Type'] == 'text/html'
            """)
        self.assertEqual(sorted((ln, k) for ln, k, _ in findings if k in th.BROWSER_KINDS), [
            (5, "non-waiting browser assertion"), (6, "header lookup with capitals"),
            (7, "non-waiting browser assertion"), (10, "header lookup with capitals")])
        self.assertEqual(counts["browser_findings"], 4)

    def test_a_file_without_a_browser_is_not_checked(self):
        counts, findings = self.scan("""
            def test_api(client):
                r = client.get('/fees/L1')
                assert r.headers['Content-Type'] == 'text/html'
            """)
        self.assertEqual(findings, [])

    def test_the_allow_browser_marker_needs_a_reason_like_allow_mock(self):
        self.assertTrue(th.ALLOW.search("x  # afs: allow-browser the count is static markup").group(1).strip())
        self.assertFalse(th.ALLOW.search("x  # afs: allow-browser").group(1).strip())


class AllowedInReportTest(unittest.TestCase):
    def test_an_exempted_line_with_a_reason_is_not_debt_and_one_without_is(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "src/shop").mkdir(parents=True)
            (root / "src/shop/service.py").write_text("def pay():\n    return 1\n")
            path = root / "test_x.py"
            path.write_text(textwrap.dedent("""
                from unittest import mock
                def test_a():
                    with mock.patch("shop.service.pay"):  # afs: allow-mock simulates a crash mid-payment
                        pass
                    with mock.patch("shop.service.pay"):  # afs: allow-mock
                        pass
                """))
            counts, findings = th.scan_file(path, th.own_packages(root, "src"))
        self.assertEqual([ln for ln, _, _ in findings], [6])
        self.assertEqual((counts["patch_own"], counts["allowed"]), (1, 1))
