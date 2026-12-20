"""afs-understand: one graph build for CI and local sessions (ADR-0095)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "afs-understand"

URLS = "from django.urls import path\n\nfrom . import views\n\nurlpatterns = [\n    path('ui/about/', views.about_page),\n]\n"
URLS_MORE = URLS.replace("]\n", "    path('about', views.about),\n]\n")
VIEWS = ("from django.http import HttpResponse\nfrom django.views.decorators.http import require_GET\n\n\n"
         "@require_GET\ndef about(request):\n    return HttpResponse('a')\n\n\n"
         "@require_GET\ndef about_page(request):\n    return HttpResponse('p')\n")
SLICE = "epic: 1\ndata_paths: {source: [], target: []}\nentry_points:\n  target:\n    - endpoint=GET /ui/about/\n"
# stands in for the pinned Graphify: an empty language-level graph, as `graphify extract` writes it
FAKE_GRAPHIFY = ("#!/bin/sh\nmkdir -p graphify-out\n[ \"$GRAPHIFY_BACKEND\" = none ] || exit 9\n"
                 "echo '{\"directed\": true, \"multigraph\": false, \"graph\": {\"schema_version\": 1}, \"nodes\": [], \"links\": [], "
                 "\"hyperedges\": []}' > graphify-out/graph.json\n")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Build(unittest.TestCase):
    def setUp(self):
        self.d = d = pathlib.Path(tempfile.mkdtemp())
        git(d, "init", "-q", "-b", "main")
        git(d, "config", "user.email", "t@example.com")
        git(d, "config", "user.name", "t")
        files = {".migration/profile.yaml": "graph:\n  target_paths: [src]\n  enrich:\n    target: [django]\n",
                 ".migration/slices/info.yaml": SLICE,
                 "config/urls.py": "from django.urls import include, path\n\nurlpatterns = [path('', include('src.info.urls'))]\n",
                 "src/__init__.py": "", "src/info/__init__.py": "", "src/info/urls.py": URLS, "src/info/views.py": VIEWS}
        for p, text in files.items():
            (d / p).parent.mkdir(parents=True, exist_ok=True)
            (d / p).write_text(text)
        git(d, "add", "-A")
        git(d, "commit", "-qm", "base")
        self.graphify = d.parent / f"{d.name}-graphify"
        self.graphify.write_text(FAKE_GRAPHIFY)
        self.graphify.chmod(0o755)

    def run_tool(self, *args, env=None):
        e = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GITHUB_TOKEN", "AFS_GRAPHIFY")}
        e.update(env or {"AFS_GRAPHIFY": str(self.graphify)})
        return subprocess.run([sys.executable, str(TOOL), *args], cwd=self.d, capture_output=True, text=True, env=e)

    def out(self):
        return self.d / ".afs-graphs/target/full"

    def snapshot(self):
        return dict(l.split(": ", 1) for l in (self.out() / "SNAPSHOT.txt").read_text().splitlines())

    def endpoints(self):
        g = json.loads((self.out() / "knowledge-graph.json").read_text())
        return {n["name"] for n in g["nodes"] if n.get("type") == "endpoint"}

    def test_a_deterministic_build_needs_no_llm_and_stays_out_of_git(self):
        r = self.run_tool("--side", "target", "--deterministic")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("GET /ui/about/", self.endpoints())
        snap = self.snapshot()
        self.assertEqual(snap["depth"], "deterministic")
        self.assertEqual(snap["run"], "local")
        self.assertEqual(snap["tree.src"], git(self.d, "rev-parse", "HEAD:src"))
        self.assertEqual(json.loads((self.out() / "knowledge-graph.json").read_text())["project"]["gitCommitHash"],
                         git(self.d, "rev-parse", "HEAD"))
        self.assertTrue((self.out() / "graph-check.md").is_file())
        self.assertEqual(git(self.d, "status", "--porcelain"), "", "a local graph is never committed by accident")

    def test_the_working_tree_is_analysed_and_can_never_pass_as_fresh(self):
        (self.d / "src/info/urls.py").write_text(URLS_MORE)
        r = self.run_tool("--side", "target", "--deterministic", "--working-tree")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("GET /about", self.endpoints(), "the uncommitted route is in the graph")
        self.assertEqual(self.snapshot()["tree.src"], "working-tree")
        r = self.run_tool("--side", "target", "--deterministic")
        self.assertNotIn("GET /about", self.endpoints(), "without --working-tree: HEAD")

    def test_gate_fails_on_an_unowned_endpoint_as_acceptance_would(self):
        (self.d / "src/info/urls.py").write_text(URLS_MORE)
        r = self.run_tool("--side", "target", "--deterministic", "--working-tree", "--gate")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("endpoint=GET /about", r.stdout + r.stderr)
        (self.d / ".migration/slices/info.yaml").write_text(SLICE + "    - endpoint=GET /about\n")
        r = self.run_tool("--side", "target", "--deterministic", "--working-tree", "--gate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_full_build_without_a_token_uses_the_signed_in_user(self):
        """WSL, 2026-12-20: the SDK signs in as the Copilot CLI user when no token is set."""
        plugin = self.d.parent / f"{self.d.name}-ua"
        plugin.mkdir()
        fake = self.d.parent / f"{self.d.name}-py"
        fake.write_text("#!/bin/sh\necho \"TOKEN=[$GITHUB_TOKEN]\"\nexit 3\n")
        fake.chmod(0o755)
        r = self.run_tool("--side", "target", "--plugin", str(plugin), "--python", str(fake))
        self.assertIn("signs in as your Copilot CLI user", r.stdout)
        self.assertIn("TOKEN=[]", r.stdout, "understand.py ran, with no token")

    def test_no_graphify_names_the_setup_step(self):
        r = self.run_tool("--side", "target", "--deterministic", env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("`graphify` step", r.stderr)

    def test_ci_output_records_its_run(self):
        r = self.run_tool("--side", "target", "--deterministic", "--out", ".migration/graphs/target/full",
                          "--run-url", "https://github.com/o/r/actions/runs/1", "--identity", "abc123")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        snap = (self.d / ".migration/graphs/target/full/SNAPSHOT.txt").read_text()
        self.assertIn("run: https://github.com/o/r/actions/runs/1", snap)
        self.assertIn("target_commit: abc123", snap)


class Wiring(unittest.TestCase):
    def test_the_workflow_builds_with_the_same_tool(self):
        text = (ROOT / "templates/target/afs-understand.yml").read_text()
        self.assertIn("python .migration/harness/tools/afs-understand --side \"$SIDE\"", text)
        self.assertNotIn("enrich_graph.py", text, "the build steps live in the tool, not the workflow")

    def test_sessions_get_graphify_in_the_cloud_and_locally(self):
        self.assertIn("understand graphify", (ROOT / "templates/target/copilot-setup-steps.yml").read_text())
        self.assertIn('"graphify"', (ROOT / "tools/afs-session-setup").read_text())

    def test_the_graphify_lock_installs_on_arm(self):
        """The local worker runs on Windows on ARM: every compiled package needs its aarch64 wheel's hash too."""
        for line in (ROOT / "tools/locks/graphify.lock").read_text().splitlines():
            if "==" in line and not line.startswith(("graphifyy", "networkx")):
                self.assertGreaterEqual(line.count("--hash="), 2, line.split()[0])


if __name__ == "__main__":
    unittest.main()
