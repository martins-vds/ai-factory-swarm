"""check_entry_points.py: an endpoint a PR adds must be owned by a slice (ADR-0094)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "check_entry_points.py"

URLS_BASE = "from django.urls import path\n\nfrom . import views\n\nurlpatterns = [\n    path('ui/about/', views.about_page),\n]\n"
URLS_MORE = ("from django.urls import path\n\nfrom . import views\n\nurlpatterns = [\n"
             "    path('ui/about/', views.about_page),\n    path('about', views.about),\n]\n")
VIEWS = ("from django.http import HttpResponse\n"
         "from django.views.decorators.http import require_GET\n\n\n"
         "@require_GET\ndef about(request):\n    return HttpResponse('a')\n\n\n"
         "@require_GET\ndef about_page(request):\n    return HttpResponse('p')\n")
CONFIG = "from django.urls import include, path\n\nurlpatterns = [path('', include('src.info.urls'))]\n"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class EntryPoints(unittest.TestCase):
    def repo(self, enrich=("django",)):
        d = pathlib.Path(tempfile.mkdtemp())
        git(d, "init", "-q", "-b", "main")
        git(d, "config", "user.email", "t@example.com")
        git(d, "config", "user.name", "t")
        files = {
            ".migration/profile.yaml": "graph:\n  enrich:\n    target: [" + ", ".join(enrich) + "]\n",
            ".migration/slices/info.yaml": "epic: 1\ndata_paths: {source: [], target: []}\nentry_points:\n"
                                           "  target:\n    - endpoint=GET /ui/about/\n",
            "config/urls.py": CONFIG,
            "src/__init__.py": "", "src/info/__init__.py": "",
            "src/info/urls.py": URLS_BASE, "src/info/views.py": VIEWS,
        }
        for p, text in files.items():
            (d / p).parent.mkdir(parents=True, exist_ok=True)
            (d / p).write_text(text)
        git(d, "add", "-A")
        git(d, "commit", "-qm", "base")
        git(d, "checkout", "-qb", "work")
        return d

    def run_tool(self, d, base="main"):
        env = dict(os.environ)
        env.pop("GITHUB_ACTIONS", None)
        return subprocess.run([sys.executable, str(TOOL), "--base", base, "--root", str(d)],
                              capture_output=True, text=True, env=env)

    def commit(self, d, path, text):
        (d / path).write_text(text)
        git(d, "commit", "-qam", "change")

    def test_a_new_route_no_slice_owns_fails(self):
        """Synthetic LI-03: new About routes passed every per-PR gate and failed only at acceptance."""
        d = self.repo()
        self.commit(d, "src/info/urls.py", URLS_MORE)
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("endpoint=GET /about is new in this PR and owned by no slice", r.stdout)
        self.assertIn("file=src/info/urls.py", r.stdout)
        self.assertNotIn("/ui/about/ is new", r.stdout)

    def test_the_route_listed_in_its_slice_passes(self):
        d = self.repo()
        (d / "src/info/urls.py").write_text(URLS_MORE)
        (d / ".migration/slices/info.yaml").write_text(
            "epic: 1\ndata_paths: {source: [], target: []}\nentry_points:\n  target:\n"
            "    - endpoint=GET /ui/about/\n    - endpoint=GET /about\n")
        git(d, "commit", "-qam", "own it")
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("added_unowned=0", r.stdout)

    def test_an_endpoint_unowned_before_the_pr_is_left_to_acceptance(self):
        d = self.repo()
        git(d, "checkout", "-q", "main")
        self.commit(d, "src/info/urls.py", URLS_MORE)            # unowned, already on the base
        git(d, "checkout", "-q", "work")
        git(d, "merge", "-q", "main")
        self.commit(d, "src/info/views.py", VIEWS + "\n# unrelated\n")
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("unowned=1 added_unowned=0", r.stdout)

    def test_a_venv_in_the_clone_is_not_the_target(self):
        """LI-AUDIT2 rerun: the session's venv inside the clone gave 51 "new" endpoints (Django's own)."""
        d = self.repo()
        venv = d / ".afs-local/venv/lib/python3.12/site-packages/thirdparty"
        venv.mkdir(parents=True)
        (venv / "__init__.py").write_text("")
        (venv / "urls.py").write_text(URLS_MORE.replace("from . import views", "from src.info import views"))
        cmds = venv / "management/commands"
        cmds.mkdir(parents=True)
        (cmds / "migrate.py").write_text("from django.core.management.base import BaseCommand\n\n\n"
                                         "class Command(BaseCommand):\n    def handle(self, *a, **k):\n        pass\n")
        with open(d / ".git/info/exclude", "a") as f:
            f.write("/.afs-local/\n")
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("added_unowned=0", r.stdout)

    def test_an_uncommitted_route_counts(self):
        d = self.repo()
        (d / "src/info/urls.py").write_text(URLS_MORE)               # not committed yet
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_no_enrichers_skips(self):
        d = self.repo(enrich=())
        self.commit(d, "src/info/urls.py", URLS_MORE)
        r = self.run_tool(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("skipped", r.stdout)

    def test_the_base_worktree_is_removed(self):
        d = self.repo()
        self.run_tool(d)
        self.assertEqual(len(git(d, "worktree", "list").splitlines()), 1)


class RulePackEnrichers(unittest.TestCase):
    """M7: the profile named the azure-functions rule pack, and this check crashed (KeyError), knowing only the
    hand-written enrichers."""

    FN = ("using Microsoft.AspNetCore.Http;\nusing Microsoft.AspNetCore.Mvc;\nusing Microsoft.Azure.Functions.Worker;\n\n"
          "namespace Garage.Functions;\n\npublic class VehicleFunctions\n{\n"
          "    [Function(\"ListVehicles\")]\n"
          "    public IActionResult List([HttpTrigger(AuthorizationLevel.Anonymous, \"get\", Route = \"vehicles\")] "
          "HttpRequest req) => new OkResult();\n%s}\n")
    MORE = ("    [Function(\"AddVehicle\")]\n"
            "    public IActionResult Add([HttpTrigger(AuthorizationLevel.Function, \"post\", Route = \"vehicles\")] "
            "HttpRequest req) => new OkResult();\n")

    def test_a_function_a_pr_adds_is_found_by_the_rule_pack(self):
        d = pathlib.Path(tempfile.mkdtemp())
        git(d, "init", "-q", "-b", "main")
        git(d, "config", "user.email", "t@example.com")
        git(d, "config", "user.name", "t")
        files = {".migration/profile.yaml": "graph:\n  enrich:\n    target: [azure-functions]\n",
                 ".migration/slices/fleet.yaml": "epic: 1\ndata_paths: {source: [], target: []}\nentry_points:\n"
                                                 "  target:\n    - endpoint=GET /api/vehicles\n",
                 "src/Garage.Functions/Garage.Functions.csproj": "<Project Sdk=\"Microsoft.NET.Sdk\" />\n",
                 "src/Garage.Functions/VehicleFunctions.cs": self.FN % ""}
        for path, text in files.items():
            (d / path).parent.mkdir(parents=True, exist_ok=True)
            (d / path).write_text(text)
        git(d, "add", "-A")
        git(d, "commit", "-qm", "base")
        git(d, "checkout", "-qb", "work")
        (d / "src/Garage.Functions/VehicleFunctions.cs").write_text(self.FN % self.MORE)
        git(d, "commit", "-qam", "add")
        env = dict(os.environ)
        env.pop("GITHUB_ACTIONS", None)
        r = subprocess.run([sys.executable, str(TOOL), "--base", "main", "--root", str(d)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("POST /api/vehicles is new in this PR", r.stdout)
        self.assertNotIn("Traceback", r.stderr)


class Wiring(unittest.TestCase):
    def test_the_gates_job_runs_it_against_the_prs_base(self):
        text = (ROOT / "templates/target/afs-harness-check.yml").read_text()
        self.assertIn("check_entry_points.py --base \"origin/${{{{ github.event.pull_request.base.ref }}}}\"", text)

    def test_bootstrap_installs_it(self):
        self.assertIn('"check_entry_points.py"', (ROOT / "tools/bootstrap.py").read_text())

    def test_the_finish_check_asks_for_it(self):
        text = (ROOT / "tools/afs-finish-check").read_text()
        self.assertIn("check_entry_points.py", text)
        self.assertIn('"entry-points:"', text)


if __name__ == "__main__":
    unittest.main()
