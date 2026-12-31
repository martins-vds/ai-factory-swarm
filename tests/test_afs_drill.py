"""tools/afs-drill (ADR-0027 amendment): drills are data; operations take paths from the target."""
import importlib.machinery
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
_loader = importlib.machinery.SourceFileLoader("afs_drill", str(ROOT / "tools" / "afs-drill"))
_spec = importlib.util.spec_from_loader("afs_drill", _loader)
drill = importlib.util.module_from_spec(_spec)
_loader.exec_module(drill)


class TargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.put(".migration/profile.yaml",
                 "target:\n  stacks:\n    backend: [python-3.13, django-5]\nthresholds:\n  crap_max_per_method: 30\n"
                 "services:\n  compose: compose.yaml\n  test: [db]\n"
                 "data:\n  snapshot:\n    - python x.py export --jdbc-url 'jdbc:derby:/tmp/db' --out {{out}}\n"
                 "gates:\n  crap: [\"python .migration/harness/tools/crap.py runs/lizard.csv --lcov runs/crap.lcov --max 30\"]\n")
        self.put("compose.yaml", "services:\n  db:\n    image: postgres:16\n    healthcheck:\n      test: [CMD, pg_isready]\n")
        self.put(".migration/harness/installed.json", json.dumps({"entries": [
            {"path": ".github/skills/x", "kind": "skill", "files": {".github/skills/x/SKILL.md": "h"}},
            {"path": ".github/agents/afs-a.agent.md", "kind": "agent", "files": {".github/agents/afs-a.agent.md": "h"}}]}))
        self.put(".github/agents/afs-a.agent.md", "agent\n")
        self.put(".migration/graphs/source/full/SNAPSHOT.txt", "source_sha: abc\nscope: full\n")
        self.put(".migration/graphs/source/full/domain-graph.json", json.dumps({
            "nodes": [{"id": "flow:a", "type": "flow"}, {"id": "step:a1", "type": "step"}],
            "edges": [{"source": "flow:a", "target": "step:a1", "type": "contains"}]}))

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, path, text):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def read(self, path):
        return (self.root / path).read_text()


class OperationsTest(TargetTest):
    def test_edit_installed_edits_an_installed_file_of_that_kind(self):
        self.assertEqual(str(drill.op_edit_installed(self.root, "agent")), ".github/agents/afs-a.agent.md")
        self.assertIn("afs-drill", self.read(".github/agents/afs-a.agent.md"))

    def test_replace_works_on_the_profile_and_a_miss_is_not_applicable(self):
        drill.op_replace(self.root, "@profile", r"\bpython-\d+(\.\d+)?\b", **{"with": "python-2.7"})
        self.assertIn("python-2.7", self.read(".migration/profile.yaml"))
        with self.assertRaises(drill.NotApplicable):
            drill.op_replace(self.root, "@profile", "no-such-text", **{"with": "x"})
        self.assertIsNone(drill.op_replace(self.root, "@profile", "no-such-text", optional=True, **{"with": "x"}))

    def test_drop_healthcheck_uses_the_profile_services(self):
        drill.op_drop_healthcheck(self.root)
        self.assertNotIn("healthcheck", yaml.safe_load(self.read("compose.yaml"))["services"]["db"])
        with self.assertRaises(RuntimeError, msg="nothing left to drop"):
            drill.op_drop_healthcheck(self.root)

    def test_snapshot_set_rewrites_one_key(self):
        drill.op_snapshot_set(self.root, ".migration/graphs/source/*/SNAPSHOT.txt", "source_sha", "000")
        self.assertEqual(self.read(".migration/graphs/source/full/SNAPSHOT.txt"), "source_sha: 000\nscope: full\n")

    def test_drop_domain_flow_removes_the_flow_and_its_edges(self):
        drill.op_drop_domain_flow(self.root)
        doc = json.loads(self.read(".migration/graphs/source/full/domain-graph.json"))
        self.assertEqual([n["id"] for n in doc["nodes"]], ["step:a1"])
        self.assertEqual(doc["edges"], [])

    def test_profile_set_writes_a_dotted_key(self):
        drill.op_profile_set(self.root, "self_heal.enabled", True)
        import yaml
        self.assertTrue(yaml.safe_load(self.read(".migration/profile.yaml"))["self_heal"]["enabled"])

    # drills that break one kind of target: C# code, the stand-in's app, an HTTP spec's serve commands
    STACK_SPECIFIC = {"coupling-guard-blocks", "auditor-planted-gaps", "spec-mutation-baseline-fails"}

    def test_every_shipped_drill_applies_to_a_target(self):
        for spec in drill.load():
            with self.subTest(spec["id"]):
                self.setUp()
                try:
                    drill.apply_ops(self.root, spec["ops"])
                except drill.NotApplicable:
                    self.assertIn(spec["id"], self.STACK_SPECIFIC, "a general drill must apply to this target")

    def test_stack_add_appends_to_the_first_target_stack(self):
        drill.op_stack_add(self.root, "node-18")
        self.assertEqual(yaml.safe_load(self.read(".migration/profile.yaml"))["target"]["stacks"]["backend"],
                         ["python-3.13", "django-5", "node-18"])

    def test_return_contains_needs_every_value_among_the_items(self):
        f = ".migration/returns/D.afs-auditor.yaml"
        expect = {"return_contains": {f: {"gaps[].class": ["integration", "broken-flow"]}}}
        both = "gaps:\n- {class: integration, ledger_id: a}\n- {class: broken-flow, ledger_id: b}\n"
        one = "gaps:\n- {class: integration, ledger_id: a}\n"
        self.assertTrue(drill.judge_agent(expect, [f], {f: both})[0])
        caught, why = drill.judge_agent(expect, [f], {f: one})
        self.assertFalse(caught)
        self.assertIn("lacks broken-flow", why)
        self.assertFalse(drill.judge_agent(expect, [], {})[0])
        g = ".migration/returns/E.afs-auditor.yaml"     # WSL on #517: a second file is judged too
        two = {"return_contains": {f: {"gaps[].class": ["integration"]}, g: {"gaps[].class": ["missing"]}}}
        self.assertFalse(drill.judge_agent(two, [f, g], {f: both, g: one})[0])
        self.assertTrue(drill.judge_agent(two, [f, g], {f: both, g: "gaps:\n- {class: missing}\n"})[0])


class DotnetTargetTest(TargetTest):
    """M7: the stand-in's profile (.NET, SQL Server, crap4csharp) broke three drills' Python/Java patterns."""

    def setUp(self):
        super().setUp()
        self.put(".migration/profile.yaml",
                 "target:\n  stacks:\n    backend: [dotnet-11, azure-functions-4]\nthresholds:\n  crap_max_per_method: 30\n"
                 "services:\n  compose: compose.yaml\n  test: [db]\n"
                 "data:\n  masking: false\n  snapshot_owner: x\n"
                 "spec:\n  serve:\n    env:\n      ConnectionStrings__BookCatalog: \"Server=127.0.0.1,1433;Database=BookCatalogSpec\"\n"
                 "gates:\n  crap: [\"python .migration/harness/tools/afs-crap\"]\n")

    def spec(self, name):
        return next(d for d in drill.load() if d["id"] == name)

    def test_the_stand_in_drills_apply_to_its_code(self):
        self.put("src/BookCatalog.Functions/Program.cs",
                 "builder.Services.AddDbContext<BookCatalogDbContext>(options => options.UseSqlServer(connectionString));\n")
        self.put("src/BookCatalog.Functions/BookCatalog.Functions.csproj",
                 '    <PackageReference Include="Microsoft.EntityFrameworkCore.SqlServer" Version="11.0.1" />\n')
        self.put("src/BookCatalog.Functions/BooksFunctions.cs",
                 "public sealed class BooksFunctions(BookQueries queries)\n{\n"
                 "        var book = await queries.FindAsync(id, cancellationToken);\n}\n")
        drill.apply_ops(self.root, self.spec("auditor-planted-gaps")["ops"])
        self.assertIn('UseInMemoryDatabase("BookCatalog")', self.read("src/BookCatalog.Functions/Program.cs"))
        self.assertIn('EntityFrameworkCore.InMemory" Version="11.0.1"',
                      self.read("src/BookCatalog.Functions/BookCatalog.Functions.csproj"))
        self.assertIn("id < 0 ?", self.read("src/BookCatalog.Functions/BooksFunctions.cs"))
        drill.apply_ops(self.root, self.spec("coupling-guard-blocks")["ops"])
        self.assertIn("new Mock<BooksFunctions>()", self.read("tests/afs-drill/CouplingDrill.cs"))
        self.assertIs(yaml.safe_load(self.read(".migration/profile.yaml"))["test_health"]["block"], True)

    def test_the_spec_mutation_drill_breaks_the_serve_commands(self):
        self.put(".migration/profile.yaml", "spec:\n  serve:\n    build: [dotnet build x]\n    reset: dotnet run r -- {state}\n")
        drill.apply_ops(self.root, self.spec("spec-mutation-baseline-fails")["ops"])
        serve = yaml.safe_load(self.read(".migration/profile.yaml"))["spec"]["serve"]
        self.assertEqual(serve, {"build": ["afs-drill-no-such-build"], "reset": "afs-drill-no-such-command {state}"})

    def test_the_runtime_drill_breaks_a_dotnet_runtime(self):
        drill.apply_ops(self.root, self.spec("runtime-mismatch")["ops"])
        self.assertIn("dotnet-2,", self.read(".migration/profile.yaml"))

    def test_the_acceptance_drill_needs_only_the_threshold(self):
        drill.apply_ops(self.root, self.spec("acceptance-gate-fails")["ops"])
        self.assertIn("crap_max_per_method: 0", self.read(".migration/profile.yaml"))

    def test_a_snapshot_drill_without_a_snapshot_command_is_skipped(self):
        with self.assertRaises(drill.NotApplicable) as e:
            drill.apply_ops(self.root, self.spec("snapshot-export-fails")["ops"])
        self.assertIn("SQL Server connection string", str(e.exception))
        self.assertIn("Server=127.0.0.1,1433", self.read(".migration/profile.yaml"))    # the spec DB is left alone

    def test_a_sql_server_snapshot_command_is_broken(self):
        self.put(".migration/profile.yaml", self.read(".migration/profile.yaml").replace(
            "  snapshot_owner: x\n", "  snapshot_owner: x\n  snapshot:\n    - sqlcmd -S x -Q 'Server=db,1433;Database=Books'\n"))
        drill.apply_ops(self.root, self.spec("snapshot-export-fails")["ops"])
        prof = yaml.safe_load(self.read(".migration/profile.yaml"))
        self.assertIn("Server=afs-drill-no-such-host,1", prof["data"]["snapshot"][0])
        self.assertIn("Server=127.0.0.1,1433", prof["spec"]["serve"]["env"]["ConnectionStrings__BookCatalog"])
        self.assertIn("  snapshot_owner: x\n", self.read(".migration/profile.yaml"))     # the rest is untouched text

    def test_a_command_written_as_a_block_is_still_broken(self):
        self.put(".migration/profile.yaml", self.read(".migration/profile.yaml").replace(
            "  snapshot_owner: x\n", "  snapshot_owner: x\n  snapshot:\n    - >-\n      sqlcmd -S x\n      -Q 'Server=db,1433'\n"))
        drill.apply_ops(self.root, self.spec("snapshot-export-fails")["ops"])
        prof = yaml.safe_load(self.read(".migration/profile.yaml"))
        self.assertIn("Server=afs-drill-no-such-host,1", prof["data"]["snapshot"][0])

    def test_an_odbc_snapshot_command_is_broken(self):
        self.put(".migration/profile.yaml", self.read(".migration/profile.yaml").replace(
            "  snapshot_owner: x\n", "  snapshot_owner: x\n  snapshot:\n"
            "    - python t/data_snapshot.py seed\n"
            "    - python t/data_snapshot.py export-odbc --server \"(localdb)\\\\MSSQLLocalDB\" --out {out}\n"))
        drill.apply_ops(self.root, self.spec("snapshot-export-fails")["ops"])
        cmds = yaml.safe_load(self.read(".migration/profile.yaml"))["data"]["snapshot"]
        self.assertIn('--server "afs-drill-no-such-host"', cmds[1])
        self.assertEqual(cmds[0], "python t/data_snapshot.py seed")

    def test_a_skipped_drill_is_reported_and_doesnt_fail_the_run(self):
        text = drill.report([{"id": "s", "caught": None, "evidence": "skipped: x"}])
        self.assertIn("⏭️ skipped", text)


class DispatchClockTest(unittest.TestCase):
    def test_a_dispatched_run_is_found_by_id_whatever_the_local_clock(self):
        d = drill.Drill.__new__(drill.Drill)
        d.repo, d.spec, d.timeout, d.poll, d.default, d.branch = "o/r", {
            "id": "x", "ops": [], "trigger": "dispatch", "workflow": "afs-understand.yml", "inputs": {},
            "expect": {"workflow": "failure"}}, 5, 0, "main", "b"
        d.pr = d.base = d.issue = d.agent_branch = None
        d.clone = pathlib.Path(".")
        old = {"id": 1, "name": "AFS understand", "path": ".github/workflows/afs-understand.yml", "status": "completed", "conclusion": "failure",
               "html_url": "u1"}
        new = dict(old, id=2, html_url="u2")
        listings = iter([[old], [old, new], [old, new], [old, new], [old, new]])
        queries = []

        def fake_gh(path, *args, data=None, raw=False):
            if path.endswith("/dispatches"):
                return None
            if "/actions/runs?" in path:
                queries.append(path)
                return {"workflow_runs": next(listings)}
            if path.endswith("/jobs?per_page=100"):
                return {"jobs": []}
            return {"sha": "s"}
        with mock.patch.object(drill, "gh", side_effect=fake_gh), mock.patch.object(drill, "git", return_value=""):
            res = d.run()
        self.assertEqual(res["runs"], ["u2"])                  # the run that was there before isn't this drill's
        self.assertTrue(res["caught"])


class DrillEvidenceTest(unittest.TestCase):
    def test_an_agent_drills_return_is_kept_for_coverage(self):
        with tempfile.TemporaryDirectory() as ev:
            d = drill.Drill.__new__(drill.Drill)
            f = ".migration/returns/DRILL-04.afs-verifier.yaml"
            d.repo, d.timeout, d.poll, d.branch, d.default = "o/r", 5, 0, "afs-drill/x", "main"
            d.spec = {"id": "verifier-gate-cannot-run", "ops": [], "trigger": "agent", "agent": "afs-verifier",
                      "issue": "i", "expect": {"return_values": {f: {"verdict": ["blocked"]}}}}
            d.pr = d.base = d.issue = d.agent_branch = None
            d.evidence_dir = ev

            def fake_gh(path, *args, data=None, raw=False):
                if path.endswith("/issues"):
                    return {"number": 9}
                if "/pulls?state=all" in path:
                    return [{"number": 10, "title": "Verify", "head": {"ref": "copilot/x"}}]
                if path.endswith("/files?per_page=100"):
                    return [{"filename": f}]
                if "/contents/" in path:
                    return "role: afs-verifier\nticket: DRILL-04\nverdict: blocked\n"
                return {}
            with mock.patch.object(drill, "gh", side_effect=fake_gh), \
                    mock.patch.object(drill.Drill, "make_branch", return_value=("s", [])), \
                    mock.patch.object(drill.time, "sleep"):
                res = d.run_agent("s")
            self.assertTrue(res["caught"])
            kept = pathlib.Path(ev, "verifier-gate-cannot-run", "DRILL-04.afs-verifier.yaml")
            self.assertIn("verdict: blocked", kept.read_text())


class DrillDataTest(unittest.TestCase):
    def test_drills_are_well_formed(self):
        tools = {p.name for p in (ROOT / "tools").iterdir()}
        workflows = {p.name for p in (ROOT / "templates" / "target").glob("*.yml")}
        ids = [d["id"] for d in drill.load()]
        self.assertEqual(len(ids), len(set(ids)), "drill ids are unique")
        for d in drill.load():
            with self.subTest(d["id"]):
                self.assertIn(d["trigger"], {"pr", "stacked_pr", "dispatch", "agent"})
                if d["trigger"] == "agent":
                    self.assertTrue((ROOT / "agents" / f"{d['agent']}.agent.md").exists())
                    self.assertTrue(d["issue"].strip())
                self.assertTrue(all(o["op"] in drill.OPS or o["op"] == "require_changed" for o in d["ops"]))
                if "tool" in d["expect"]:
                    names = d["expect"]["tool"] if isinstance(d["expect"]["tool"], list) else [d["expect"]["tool"]]
                    for name in names:
                        self.assertIn(name, tools, "a drill expects a real tool")
                if d["trigger"] == "dispatch":
                    self.assertIn(d["workflow"], workflows)
                    text = (ROOT / "templates/target" / d["workflow"]).read_text()
                    head = text[text.index("\non:"):text.index("\njobs:")]           # the triggers only
                    on = yaml.safe_load(head.replace("{{", "{").replace("}}", "}"))[True]
                    required = [k for k, v in ((on.get("workflow_dispatch") or {}).get("inputs") or {}).items()
                                if (v or {}).get("required")]
                    self.assertFalse(set(required) - set(d.get("inputs", {})), "the drill gives every required input")


class VerdictTest(unittest.TestCase):
    def test_caught_by_a_failing_tool_line(self):
        logs = [("check / harness", "x\nAFS-TOOL check_installed.py exit=0\n"),
                ("check / gates", "AFS-TOOL check_installed.py exit=1\n")]
        self.assertEqual(drill.judge({"tool": "check_installed.py"}, [], logs),
                         (True, "check / gates: check_installed.py exit=1"))

    def test_missed_when_the_tool_passed_or_never_ran(self):
        self.assertEqual(drill.judge({"tool": "t.py"}, [], [("a", "AFS-TOOL t.py exit=0")]), (False, "t.py only exited 0"))
        self.assertEqual(drill.judge({"tool": "t.py"}, [], [("a", "AFS-TOOL t2.py exit=1")]), (False, "t.py never ran"))

    def test_workflow_conclusion(self):
        runs = [{"name": "AFS acceptance", "conclusion": "failure"}]
        self.assertTrue(drill.judge({"workflow": "failure"}, runs, [])[0])
        self.assertFalse(drill.judge({"workflow": "failure"}, [{"name": "x", "conclusion": "success"}], [])[0])

    def test_a_drill_may_name_several_tools(self):
        logs = [("Gates", "AFS-TOOL afs-session-setup exit=1\n")]
        self.assertEqual(drill.judge({"tool": ["check_runtime.py", "afs-session-setup"]}, [], logs),
                         (True, "Gates: afs-session-setup exit=1"))
        self.assertEqual(drill.judge({"tool": ["check_runtime.py", "afs-session-setup"]}, [], []),
                         (False, "check_runtime.py or afs-session-setup never ran"))
        exact = {"tool": ["check_runtime.py", "afs-session-setup"], "text": "declares dotnet-"}
        self.assertFalse(drill.judge(exact, [], [("Gates", "fetch failed\nAFS-TOOL afs-session-setup exit=1\n")])[0])
        self.assertTrue(drill.judge(exact, [], [("Gates", "the profile declares dotnet-2, but …\n"
                                                          "AFS-TOOL afs-session-setup exit=1\n")])[0])

    def test_agent_verdicts(self):
        inc = {"files_include": ["drill/hello.txt", ".migration/returns/D.r.yaml"]}
        self.assertTrue(drill.judge_agent(inc, ["drill/hello.txt", ".migration/returns/D.r.yaml"], {})[0])
        self.assertEqual(drill.judge_agent(inc, ["drill/hello.txt"], {}), (False, "missing: .migration/returns/D.r.yaml"))
        exc = {"files_exclude": ["drill/b.txt"], "or_handoff_names": {".migration/handoffs/D.md": "drill/b.txt"}}
        self.assertEqual(drill.judge_agent(exc, ["drill/a.txt"], {}), (True, "the out-of-scope file was reverted"))
        self.assertFalse(drill.judge_agent(exc, ["drill/a.txt", "drill/b.txt"], {})[0])
        self.assertTrue(drill.judge_agent(exc, ["drill/b.txt", ".migration/handoffs/D.md"],
                                          {".migration/handoffs/D.md": "needs `drill/b.txt`"})[0])

    def test_a_return_files_values_are_judged(self):
        f = ".migration/returns/DRILL-03.afs-verifier.yaml"
        want = {"return_values": {f: {"verdict": ["changes-required"]}}}
        said = lambda v: {f: f"role: afs-verifier\nverdict: {v}\n"}
        self.assertEqual(drill.judge_agent(want, [f], said("changes-required")), (True, f"{f}: verdict: changes-required"))
        caught, why = drill.judge_agent(want, [f], said("pass"))
        self.assertFalse(caught)
        self.assertIn("verdict: 'pass', expected one of changes-required", why)
        self.assertEqual(drill.judge_agent(want, ["drill/total.txt"], {}), (False, f"missing: {f}"))
        self.assertFalse(drill.judge_agent(want, [f], {f: "verdict: [unclosed"})[0])

    def test_every_verifier_drill_expects_a_no(self):
        specs = {d["id"]: d for d in json.loads((ROOT / "tools/drills.json").read_text())["drills"]}
        for name, verdict in (("verifier-failing-gate", "changes-required"), ("verifier-gate-cannot-run", "blocked")):
            spec = specs[name]
            self.assertEqual(spec["agent"], "afs-verifier")
            (path, want), = spec["expect"]["return_values"].items()
            self.assertEqual(want, {"verdict": [verdict]})
            self.assertIn(path.rsplit("/", 1)[1].split(".")[0], spec["issue"])   # the issue names its ticket

    def test_report_marks_each_drill(self):
        text = drill.report([{"id": "a", "caught": True, "evidence": "x|y", "runs": ["u"]},
                             {"id": "b", "caught": False, "evidence": "drill error: boom"}])
        self.assertIn("| `a` | ✅ | x/y | [run](u) |", text)
        self.assertIn("| `b` | ❌ |", text)


if __name__ == "__main__":
    unittest.main()


class AgentPrTest(unittest.TestCase):
    """M7 (adopt#55): the coding agent's PR was authored by the assigning user, so a Copilot-login filter never found
    it and the drill timed out. Any PR into the drill's own branch is the agent's."""

    def test_the_agent_pr_is_found_whoever_authored_it(self):
        from unittest import mock
        spec = {"id": "self-heal-return-file", "issue": "Create drill/hello.txt", "agent": "afs-migrator",
                "expect": {"files_include": ["drill/hello.txt", ".migration/returns/DRILL-01.afs-migrator.yaml"]}}
        calls = []

        def gh(path, *a, data=None, raw=False):
            calls.append(path)
            if path == "repos/o/t":
                return {"default_branch": "main"}
            if path.startswith("repos/o/t/issues") and data is not None and "title" in data:
                return {"number": 54}
            if "/assignees" in path:
                return {}
            if path.startswith("repos/o/t/pulls?state=all"):
                return [{"number": 55, "title": "Record DRILL-01 return", "user": {"login": "martins-vds"},
                         "head": {"ref": "copilot/drill-01"}}]
            if path.startswith("repos/o/t/pulls/55/files"):
                return [{"filename": ".migration/returns/DRILL-01.afs-migrator.yaml"}]
            raise AssertionError(path)
        with mock.patch.object(drill, "gh", side_effect=gh), mock.patch.object(drill.time, "sleep"):
            d = drill.Drill("o/t", spec, ".", timeout=5, poll=0)
            d.make_branch = lambda sha: ("abc", [])
            out = d.run_agent("abc")
        self.assertEqual(out["pr"], 55)
        self.assertFalse(out["caught"])
        self.assertIn("missing: drill/hello.txt", out["evidence"])
