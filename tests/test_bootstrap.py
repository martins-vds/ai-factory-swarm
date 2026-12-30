"""Tests for tools/bootstrap.py and tools/check_installed.py. Offline: upstream fetches and `gh` are faked."""
import json
import re
import multiprocessing
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import bootstrap  # noqa: E402

PROFILE = ROOT / "templates/migration/profile.yaml"
CAPS = ROOT / "templates/migration/capabilities.yaml"
DJANGO_PACK = ROOT / "stacks/django.json"


def selected_packs(profile_path=None):
    """The stack packs bootstrap selects for a profile (ADR-0100)."""
    import yaml as _yaml
    return bootstrap.select_packs(_yaml.safe_load(pathlib.Path(profile_path or PROFILE).read_text()))[0]
COMPOSE = "services:\n  db:\n    image: postgres:17\n    healthcheck:\n      test: [CMD, pg_isready]\n"


def bootstrap_process(target, ready, release, pause_at, outcomes):
    original_publish = getattr(bootstrap, "publish_install", None)
    original_output = getattr(bootstrap, "_publish_output", None)
    count = 0

    def pause_publish(*args, **kwargs):
        ready.set()
        release.wait(30)
        return original_publish(*args, **kwargs)

    def pause_output(*args, **kwargs):
        nonlocal count
        result = original_output(*args, **kwargs)
        count += 1
        if ((pause_at == "after-first-output" and count == 1)
                or (pause_at == "after-agent-output" and args[-1]["path"] == ".github/agents")):
            ready.set()
            release.wait(30)
        return result

    if pause_at == "before-publish":
        bootstrap.publish_install = pause_publish
    elif pause_at in ("after-first-output", "after-agent-output"):
        bootstrap._publish_output = pause_output
    try:
        bootstrap.bootstrap(target, PROFILE, CAPS, [], offline=True)
    except BaseException as exc:
        outcomes.put(f"{type(exc).__name__}: {exc}")
    else:
        outcomes.put("ok")


def managed_snapshot(target):
    paths = (".agents/skills", ".claude/skills", ".github/agents", ".github/workflows", ".github/hooks",
             ".github/copilot-instructions.md", ".migration/harness", ".migration/source.lock",
             ".migration/profile.yaml", ".migration/capabilities.yaml", ".migration/ledger",
             ".gitignore")
    snapshot = {}
    for rel in paths:
        path = target / rel
        snapshot[rel] = "directory" if path.is_dir() else "file" if path.is_file() else "missing"
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file():
                    snapshot[str(child.relative_to(target))] = child.read_bytes()
        elif path.is_file():
            snapshot[rel] = path.read_bytes()
    return snapshot


def fake_upstream():
    """One fake repo holding every upstream path of the lock and the stack pack."""
    repo = pathlib.Path(tempfile.mkdtemp())
    (repo / "LICENSE").write_text("MIT License (fake)\n")
    for lock in [json.loads((ROOT / "skills.lock.json").read_text())] + selected_packs():
        for s in lock["skills"]:
            if s["install"] == "upstream":
                d = repo / s["path"]
                d.mkdir(parents=True, exist_ok=True)
                (d / "SKILL.md").write_text(f"---\nname: {s['name']}\ndescription: fake\n---\nbody\n")
    return repo


class BootstrapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = fake_upstream()
        cls._fetch = bootstrap.fetch
        bootstrap.fetch = lambda repo, commit, cache: cls.upstream

    @classmethod
    def tearDownClass(cls):
        bootstrap.fetch = cls._fetch
        shutil.rmtree(cls.upstream)

    def setUp(self):
        self.target = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.target)
        (self.target / "compose.yaml").write_text(COMPOSE)

    def run_bootstrap(self, caps=CAPS, **kw):
        return bootstrap.bootstrap(self.target, PROFILE, caps, [], **kw)

    def test_reinstalling_an_unchanged_checklist_keeps_its_check_time(self):
        # synthetic SY-02/SY-03: every rollout restamped checked_at, and every open PR touching the file conflicted
        self.run_bootstrap(offline=True)
        caps = self.target / ".migration/capabilities.yaml"
        doc = yaml.safe_load(caps.read_text())
        doc["checked_at"] = "2026-01-01T00:00:00Z"
        caps.write_text(yaml.safe_dump(doc, sort_keys=False))
        bootstrap.bootstrap(self.target, PROFILE, caps, [], offline=True)
        self.assertEqual(yaml.safe_load(caps.read_text())["checked_at"], "2026-01-01T00:00:00Z")
        doc = yaml.safe_load(caps.read_text())
        doc["capabilities"][0]["notes"] = "changed"
        changed = self.target.parent / f"{self.target.name}-changed.yaml"
        changed.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.addCleanup(changed.unlink)
        bootstrap.bootstrap(self.target, PROFILE, changed, [], offline=True)
        self.assertNotEqual(yaml.safe_load(caps.read_text())["checked_at"], "2026-01-01T00:00:00Z")

    def test_gitignore_keeps_bytecode_out(self):
        self.run_bootstrap(offline=True)
        self.assertIn("__pycache__/", (self.target / ".gitignore").read_text().splitlines())

    def test_an_in_repo_sources_build_output_is_ignored(self):
        """ADR-0057: synthetic SY-01 built `legacy/` in place and committed 50 files of `legacy/target/`."""
        pack = {"source_build_outputs": ["target/"]}
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / ".migration").mkdir()
            same = {"source": {"repo": "o/r", "path": "legacy"}, "target": {"repo": "o/r"}}
            bootstrap.merge_gitignore(root, [pack], bootstrap.in_repo_source_path(same))
            self.assertIn("/legacy/target/", (root / ".gitignore").read_text().splitlines())
            other = {"source": {"repo": "x/legacy", "path": "java"}, "target": {"repo": "o/r"}}   # built in .source/
            (root / ".gitignore").unlink()
            bootstrap.merge_gitignore(root, [pack], bootstrap.in_repo_source_path(other))
            self.assertNotIn("target/", (root / ".gitignore").read_text())

    def test_bootstrap_ignores_the_build_output_of_the_profiles_source_path(self):
        """The rollout of #216: source.lock is written after .gitignore, so the path must come from the profile."""
        doc = yaml.safe_load(pathlib.Path(PROFILE).read_text())
        doc["source"]["path"] = "legacy"
        doc["source"]["repo"] = doc["target"]["repo"]   # the source lives in the target repo, like synthetic
        prof = self.target.parent / f"{self.target.name}-profile.yaml"
        prof.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.addCleanup(prof.unlink)
        bootstrap.bootstrap(self.target, prof, CAPS, [], offline=True)
        self.assertIn("/legacy/target/", (self.target / ".gitignore").read_text().splitlines())

    def test_setup_steps_exclude_the_packs_build_output(self):
        self.run_bootstrap(offline=True)
        steps = (self.target / ".github/workflows/copilot-setup-steps.yml").read_text()
        self.assertIn('for p in target/; do echo "/$src/$p" >> .git/info/exclude; done', steps)

    def test_local_sessions_get_the_cloud_sessions_pins(self):
        # ADR-0085: afs-session-setup installs what copilot-setup-steps does, from the same lock and profile
        self.run_bootstrap(offline=True)
        pins = json.loads((self.target / bootstrap.SESSION_PINS).read_text())
        steps = (self.target / ".github/workflows/copilot-setup-steps.yml").read_text()
        self.assertIn(f"/releases/download/v{pins['rtk']['version']}/{pins['rtk']['asset']}", steps)
        self.assertIn(f'python-version: "{pins["python"]}"', steps)
        self.assertIn("pip install -q " + " ".join(pins["pip_packages"]), steps)
        self.assertEqual(pins["source_build_outputs"], ["target/"])
        self.assertIn("aarch64", pins["rtk"]["assets"], "ADR-0086: a local session on ARM gets an ARM build")
        self.assertIn("afs-session-setup runtimes tools services snapshot understand", steps)
        gates = (self.target / ".github/workflows/afs-harness-check.yml").read_text()
        self.assertLess(gates.index("afs-session-setup runtimes"), gates.index("check_runtime.py"),
                        "CI selects the declared JDK before checking it (ADR-0089)")
        acceptance = (self.target / ".github/workflows/afs-acceptance.yml").read_text()
        self.assertLess(acceptance.index("afs-session-setup runtimes"), acceptance.index("afs-acceptance run"),
                        "so do the acceptance gates, whose runtime gate failed on LI-ACCEPT2")
        for wf in sorted((self.target / ".github/workflows").glob("*.yml")):
            text = wf.read_text()
            if "check_runtime.py" in text or "afs-acceptance run" in text:
                self.assertIn("afs-session-setup runtimes", text, f"{wf.name} checks runtimes it never selects")
        manifest = json.loads((self.target / ".migration/harness/installed.json").read_text())
        self.assertIn(bootstrap.SESSION_PINS, [e["path"] for e in manifest["entries"]], "drift-checked")

    def test_a_profile_naming_a_missing_compose_file_is_refused(self):
        # synthetic SY-01: services.compose named compose.yaml before it existed; every CI job then failed
        (self.target / "compose.yaml").unlink()
        with self.assertRaisesRegex(bootstrap.BootstrapError, "compose.yaml.*doesn't have"):
            self.run_bootstrap(offline=True)
        self.assertFalse((self.target / ".migration/harness").exists(), "nothing installed")

    def test_only_a_released_harness_installs_by_default(self):
        with unittest.mock.patch.object(bootstrap, "harness_identity", return_value=("0.2.0", "a" * 40, True)):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "uncommitted"):
                bootstrap.check_release(False)
            bootstrap.check_release(True)
        with unittest.mock.patch.object(bootstrap, "harness_identity", return_value=("0.2.0", "b" * 40, False)), \
                unittest.mock.patch.object(bootstrap, "run", return_value=""):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "isn't on origin/main"):
                bootstrap.check_release(False)

    def test_workflows_that_install_dev_requirements_install_a_playwright_browser(self):
        # synthetic SY-03: Playwright from requirements-dev.txt had no browser; the session edited the generated
        # setup file to add one. Every workflow that installs the dev requirements installs the browser too.
        for name in ("copilot-setup-steps.yml", "afs-harness-check.yml", "afs-acceptance.yml"):
            text = (ROOT / "templates/target" / name).read_text()
            self.assertIn("requirements-dev.txt", text)
            self.assertIn("playwright install --with-deps chromium", text, name)
            self.assertIn('python -c "import playwright"', text, name)

    def test_every_workflow_declares_its_permissions(self):
        # ADR-0039: a target may set read-only default workflow permissions; no harness workflow relies on the default
        for wf in sorted((ROOT / "templates/target").glob("*.yml")):
            with self.subTest(wf.name):
                self.assertRegex(wf.read_text(), r"(?m)^\s*permissions:", wf.name)

    def test_a_tool_piped_into_tee_keeps_its_exit(self):
        # M7: afs-refactor.yml ran `afs-refactor-ticket … | tee`, bash -e without pipefail, so the tool's exit 1 was lost
        # and the run was green. A step that pipes a harness tool must set pipefail or read PIPESTATUS.
        def run_blocks(text):          # templates hold {placeholders}, so read the `run:` blocks as text
            lines = text.splitlines()
            for i, line in enumerate(lines):
                m = re.match(r"^(\s*)(?:- )?run: (.*)$", line)
                if not m:
                    continue
                body, indent = [m.group(2)], len(m.group(1))
                for nxt in lines[i + 1:]:
                    if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                        break
                    body.append(nxt)
                yield i + 1, "\n".join(body)
        checked = 0
        for wf in sorted((ROOT / "templates/target").glob("*.yml")):
            for line_no, run in run_blocks(wf.read_text()):
                if re.search(r"harness/tools/(?:[^\n]|\\\n)*\|\s*tee\b", run):   # one command, continuations too
                    checked += 1
                    with self.subTest(wf.name, line=line_no):
                        self.assertRegex(run, r"set -o pipefail|PIPESTATUS", f"{wf.name}:{line_no}")
        self.assertGreaterEqual(checked, 3)

    def test_a_workflow_installs_what_its_tools_import(self):
        # M7: afs-refactor.yml's hand pip list lacked jsonschema, and afs-refactor-ticket exited 1 on every run
        tools = ROOT / "tools"

        def needs_jsonschema(name, seen):
            f = tools / name
            if name in seen or not f.is_file():
                return False
            seen.add(name)
            text = f.read_text(errors="ignore")
            if re.search(r"^\s*(?:import jsonschema|from jsonschema)|ensure\([^)]*jsonschema", text, re.M):
                return True
            return any(needs_jsonschema(f"{m}.py", seen) for m in set(re.findall(r"^\s*(?:import|from) (\w+)", text, re.M)))
        for wf in sorted((ROOT / "templates/target").glob("*.yml")):
            text = wf.read_text()
            called = set(re.findall(r"harness/tools/([A-Za-z0-9_.-]+)", text))
            needing = sorted(c for c in called if needs_jsonschema(c, set()))
            if needing:
                with self.subTest(wf.name):
                    self.assertRegex(text, r"pip install[^\n]*(\{pip_packages\}|jsonschema)",
                                     f"{wf.name} calls {needing}, which import jsonschema")

    def test_the_snapshot_runs_on_the_profiles_runner(self):
        # M7 (stand-in #245): LocalDB only opens on Windows, so the runner comes from data.snapshot_runner
        text = (ROOT / "templates/target/afs-snapshot.yml").read_text()
        self.assertIn("runs-on: ${{{{ needs.plan.outputs.runner }}}}", text)
        self.assertIn("d.get('snapshot_runner') or 'ubuntu-latest'", text)
        self.assertIn("shell: bash", text)
        self.assertIn("if: runner.os == 'Windows'", text)
        # stand-in run 52446327755: a `bash` that Python starts on Windows is the WSL launcher, not Git Bash
        self.assertNotIn('subprocess.run(["bash"', text)
        self.assertIn("while IFS= read -r -d '' cmd; do", text)
        # stand-in run 52459261920: an unquoted D:\\a\\_temp lost its backslashes in bash
        self.assertIn('out="${{RUNNER_TEMP//\\\\//}}/afs-snapshot"', text)
        self.assertIn("shlex.quote(sys.argv[1])", text)

    def test_every_label_a_worker_reads_or_a_workflow_waits_for_is_created(self):
        # M7: adopt had no afs:worker:self-hosted, so labelling a ticket for the self-hosted runner failed
        names = {n for n, _, _ in bootstrap.LABELS}
        worker = (ROOT / "tools/afs-worker").read_text()
        wanted = set(re.findall(r'"(afs:(?:worker:local|claimed|delivered|handoff))"', worker))
        wanted |= set(re.findall(r"label\.name == '(afs:[a-z:-]+)'", (ROOT / "templates/target/afs-self-hosted.yml").read_text()))
        self.assertTrue({"afs:worker:local", "afs:worker:self-hosted"} <= wanted, wanted)
        self.assertEqual(sorted(wanted - names), [])

    def test_every_tool_a_workflow_calls_is_installed(self):
        # #130 shipped afs-stack-refresh.yml calling stack_refresh.py, which HARNESS_TOOLS didn't list
        called = set()
        for wf in (ROOT / "templates/target").glob("*.yml"):
            called |= set(re.findall(r"\.migration/harness/tools/([A-Za-z0-9_./-]*[A-Za-z0-9_-])", wf.read_text()))
        self.assertTrue(called)
        self.assertEqual(sorted(called - set(bootstrap.HARNESS_TOOLS)), [])

    def caps_with_new_gap(self):
        doc = yaml.safe_load(CAPS.read_text())
        for c in doc["capabilities"]:
            if c["status"] == "gap":
                c["ticket"] = "new"
        p = self.target.parent / f"{self.target.name}-caps.yaml"
        p.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.addCleanup(p.unlink)
        return p

    def test_installs_everything_and_passes_its_own_checks(self):
        r = self.run_bootstrap()
        lock = json.loads((ROOT / "skills.lock.json").read_text())
        self.assertEqual(r["skills"], len(lock["skills"]) + sum(len(pk["skills"]) for pk in selected_packs()))
        self.assertEqual(r["agents"], 7)   # Specialist Migrator (ADR-0042), Bootstrapper (0046), Slice Coordinator (0050)
        for f in [".migration/source.lock", ".migration/profile.yaml", ".migration/capabilities.yaml",
                  ".migration/harness/tools/afs-run", ".migration/harness/tools/check_stack_base.py",
                  ".migration/harness/tools/check_domain_coverage.py",
                  ".migration/harness/tools/afs-acceptance",
                  ".migration/harness/installed.json",
                  ".github/hooks/rtk-rewrite.json", ".github/workflows/copilot-setup-steps.yml",
                  ".github/workflows/afs-harness-check.yml", ".agents/skills/django-patterns/PROVENANCE.md",
                  ".agents/skills/django-patterns/LICENSE", ".agents/skills/afs-wayfinder/PROVENANCE.md"]:
            self.assertTrue((self.target / f).exists(), f)
        self.assertTrue(os.access(self.target / ".migration/harness/tools/afs-run", os.X_OK))
        for wf in ("copilot-setup-steps.yml", "afs-harness-check.yml", "afs-understand.yml", "afs-acceptance.yml",
                   "afs-spec-mutation.yml"):
            doc = yaml.safe_load((self.target / ".github/workflows" / wf).read_text())
            self.assertIn("jobs", doc)
        # M7: the spec-mutation report on GitHub's x64 runner, a report the operator dispatches, never a gate
        sm = yaml.safe_load((self.target / ".github/workflows/afs-spec-mutation.yml").read_text())
        self.assertEqual(sorted(sm["jobs"]), ["publish", "report"])
        steps = [st.get("name") or st.get("uses") for st in sm["jobs"]["report"]["steps"]]
        self.assertIn("Start real test services", steps)
        run = next(st["run"] for st in sm["jobs"]["report"]["steps"] if st.get("name") == "Run the spec-mutation report")
        self.assertIn("afs-mutation --all --spec", run)
        self.assertIn("${PIPESTATUS[0]}", run)
        self.assertIn('cp .migration/evidence/mutants/*.spec.md "$OUT/"', run)
        self.assertIn("copilot-setup-steps", yaml.safe_load(
            (self.target / ".github/workflows/copilot-setup-steps.yml").read_text())["jobs"])
        checks = yaml.safe_load((self.target / ".github/workflows/afs-harness-check.yml").read_text())["jobs"]
        self.assertEqual(checks["stack-base"]["steps"][0]["with"]["fetch-depth"], 0)
        self.assertIn("check_stack_base.py", checks["stack-base"]["steps"][1]["run"])
        for job in ("harness", "return-contract", "gates"):
            self.assertEqual(checks[job]["needs"], "stack-base")
        installs = [s.get("run", "") for s in checks["return-contract"]["steps"]]
        self.assertTrue(any("pip install" in cmd and {"pyyaml", "jsonschema"} <= set(cmd.split())
                            for cmd in installs))
        closure = yaml.safe_load((self.target / ".github/workflows/afs-map-fog.yml").read_text())["jobs"]["rewalk"]
        self.assertEqual(closure["permissions"], {"issues": "write", "pull-requests": "read", "contents": "read"})
        self.assertIn("github.event.repository.default_branch", closure["steps"][0]["with"]["ref"])
        self.assertEqual(closure["steps"][0]["with"]["fetch-depth"], 0)
        self.assertTrue(any("pip install" in s.get("run", "") and
                            {"pyyaml", "jsonschema"} <= set(s["run"].split()) for s in closure["steps"]))
        reconciliation = next(i for i, step in enumerate(closure["steps"])
                              if "ticket_guard.py" in step.get("run", ""))
        returns = next(i for i, step in enumerate(closure["steps"])
                       if "check_slice_returns.py" in step.get("run", ""))
        self.assertLess(reconciliation, returns)
        self.assertIn("--reconcile-epic", closure["steps"][reconciliation]["run"])
        self.assertIn("--reopen", closure["steps"][reconciliation]["run"])
        # ADR-0018: the workflows' Python is the profile's declared python-X.Y, not a harness default.
        prof = yaml.safe_load((self.target / ".migration/profile.yaml").read_text())
        want = next(s.split("-", 1)[1] for s in prof["target"]["stacks"]["backend"] if s.startswith("python-"))
        for wf in ("copilot-setup-steps.yml", "afs-harness-check.yml", "afs-acceptance.yml"):
            self.assertIn(f'python-version: "{want}"', (self.target / ".github/workflows" / wf).read_text())
        for cmd in (["python3", ".migration/harness/tools/check_installed.py"],
                    ["python3", ".migration/harness/tools/validate.py", ".migration"]):
            out = subprocess.run(cmd, cwd=self.target, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        lock_text = (self.target / ".migration/source.lock").read_text()
        self.assertIn("sha: c2df7607e3b6a997dd27eb2917bc33e4ec0f6692", lock_text)
        self.assertEqual((self.target / ".gitignore").read_text(), ".source/\n/.source\n.migration/runs/\n.migration/data/snapshot/\n.migration/data/target-export/\n__pycache__/\n*.afs-spec-mutation\n")

    def test_domain_coverage_dispatch_is_optional_and_wired_to_the_graph_gate(self):
        self.run_bootstrap()
        workflow = self.target / ".github/workflows/afs-understand.yml"
        doc = yaml.safe_load(workflow.read_text())
        dispatch = doc[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(dispatch["domain_entry_points"]["default"], "")
        self.assertFalse(dispatch["domain_entry_points"]["required"])
        run = next(step["run"] for step in doc["jobs"]["understand"]["steps"]
                   if step.get("name") == "Run /understand and /understand-domain")
        self.assertIn('domain_args+=(--domain-entry-point "$entry")', run)
        self.assertNotIn("${{ inputs.domain_entry_points }}", run)
        text = workflow.read_text()
        self.assertIn("AFS_DOMAIN_ENTRY_POINTS:", text)
        self.assertIn("--domain-entry-point", text)
        # ADR-0095: the build is afs-understand, the command local sessions run too; it defers domain coverage
        # until after enrichment
        self.assertIn('afs-understand --side "$SIDE"', run)
        self.assertIn('"${domain_args[@]}"', run)
        tool = (self.target / ".migration/harness/tools/afs-understand").read_text()
        self.assertIn('cmd.append("--defer-domain-coverage")', tool)
        self.assertLess(tool.index('"enrich_graph.py"'), tool.index('"check_domain_coverage.py"'))
        self.assertIn('AFS_GRAPH_MODEL: ${{ inputs.model }}', text)

    def test_acceptance_workflow_is_manual_durable_and_preserves_failed_evidence(self):
        self.run_bootstrap()
        text = (self.target / ".github/workflows/afs-acceptance.yml").read_text()
        doc = yaml.safe_load(text)
        # PyYAML's YAML 1.1 parser treats the Actions key "on" as True.
        self.assertEqual(set(doc[True]), {"workflow_dispatch"})
        self.assertEqual(doc["permissions"], {"contents": "read"})
        job = doc["jobs"]["acceptance"]
        self.assertEqual(job["timeout-minutes"], 360)
        run = next(s for s in job["steps"] if "afs-acceptance run" in s.get("run", ""))
        self.assertEqual(run["timeout-minutes"], 330)
        self.assertIn('--ticket "$AFS_ACCEPTANCE_TICKET"', run["run"])
        self.assertNotIn("${{ inputs.ticket }}", run["run"], "dispatch input is data, not shell source")
        upload = next(s for s in job["steps"] if s.get("uses") == "actions/upload-artifact@v4")
        self.assertEqual(upload["if"], "always()")
        self.assertTrue(upload["with"]["include-hidden-files"])
        self.assertIn("github.sha", upload["with"]["name"])
        checks = (self.target / ".github/workflows/afs-harness-check.yml").read_text()
        self.assertNotIn("mutation_full", checks, "ordinary per-PR gates remain unchanged")

    def test_instruction_blocks_preserve_team_content_and_are_idempotent(self):
        ci = self.target / ".github/copilot-instructions.md"
        ci.parent.mkdir(parents=True)
        ci.write_text("# Team notes\nKeep this.\n")
        self.run_bootstrap()
        first = ci.read_text()
        self.assertTrue(first.startswith("<!-- afs-instructions v"))
        self.assertIn("# Team notes\nKeep this.\n", first)
        self.assertLess(first.index("Keep this."), first.index("<!-- rtk-instructions v2 -->"))
        self.assertTrue(first.endswith("<!-- /rtk-instructions -->\n"))
        self.run_bootstrap()
        self.assertEqual(ci.read_text(), first)
        self.assertEqual(first.count("<!-- afs-instructions"), 1)

    def test_skills_live_under_agents_and_claude_links_to_them(self):
        """ADR-0114: one copy under .agents/skills (Copilot, Codex and others read it), a relative link per skill
        under .claude/skills (Claude Code); the old .github/skills copy goes; the repo's own Claude skills stay."""
        import os
        old = self.target / ".github/skills/afs-ledger"
        old.mkdir(parents=True)
        (old / "SKILL.md").write_text("old copy")
        own = self.target / ".claude/skills/team-notes"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("ours")
        stale = self.target / ".claude/skills/afs-retired"
        os.symlink("../../.agents/skills/afs-retired", stale, target_is_directory=True)
        self.run_bootstrap()
        link = self.target / ".claude/skills/afs-ledger"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../../.agents/skills/afs-ledger")
        self.assertEqual((link / "SKILL.md").read_text(), (self.target / ".agents/skills/afs-ledger/SKILL.md").read_text())
        self.assertFalse((self.target / ".github/skills").exists(), "the pre-ADR-0114 copy is removed")
        self.assertEqual((own / "SKILL.md").read_text(), "ours", "the repo's own Claude skill is kept")
        self.assertFalse(stale.is_symlink(), "a link to a skill the harness no longer installs is removed")
        out = subprocess.run([sys.executable, str(self.target / ".migration/harness/tools/check_installed.py"),
                              "--root", str(self.target)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout)
        link.unlink()
        os.symlink("../../.agents/skills/afs-handoff", link, target_is_directory=True)
        out = subprocess.run([sys.executable, str(self.target / ".migration/harness/tools/check_installed.py"),
                              "--root", str(self.target)], capture_output=True, text=True)
        self.assertIn("edited: .claude/skills/afs-ledger (links to ../../.agents/skills/afs-handoff", out.stdout)
        link.unlink()
        link.write_text("../../.agents/skills/afs-ledger\n")   # a checkout without symlinks (Windows)
        out = subprocess.run([sys.executable, str(self.target / ".migration/harness/tools/check_installed.py"),
                              "--root", str(self.target)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_rerun_replaces_harness_owned_files(self):
        self.run_bootstrap()
        (self.target / ".agents/skills/afs-ledger/SKILL.md").write_text("edited")
        (self.target / ".github/agents/afs-stale.agent.md").write_text("stale")
        (self.target / ".github/agents/team.agent.md").write_text("team agent")
        self.run_bootstrap()
        self.assertNotEqual((self.target / ".agents/skills/afs-ledger/SKILL.md").read_text(), "edited")
        self.assertFalse((self.target / ".github/agents/afs-stale.agent.md").exists())
        self.assertTrue((self.target / ".github/agents/team.agent.md").exists())

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink support")
    def test_team_agent_symlink_survives_bootstrap_without_dereferencing(self):
        source = self.target / ".github/team-template.md"
        source.parent.mkdir(parents=True)
        source.write_text("Existing team-owned agent content\n")
        agent = self.target / ".github/agents/team.agent.md"
        agent.parent.mkdir()
        agent.symlink_to("../team-template.md")

        self.run_bootstrap(offline=True)

        self.assertTrue(agent.is_symlink())
        self.assertEqual(agent.readlink(), pathlib.Path("../team-template.md"))
        self.assertEqual(agent.read_text(), "Existing team-owned agent content\n")

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink support")
    def test_dangling_team_symlink_survives_bootstrap(self):
        agent = self.target / ".github/agents/team.agent.md"
        agent.parent.mkdir(parents=True)
        agent.symlink_to("../missing-team-template.md")

        self.run_bootstrap(offline=True)

        self.assertTrue(agent.is_symlink())
        self.assertEqual(agent.readlink(), pathlib.Path("../missing-team-template.md"))
        self.assertFalse(agent.exists())

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink support")
    def test_symlink_creation_failure_leaves_live_install_unchanged(self):
        self.run_bootstrap()
        agent = self.target / ".github/agents/team.agent.md"
        agent.symlink_to("../missing-team-template.md")
        before = managed_snapshot(self.target)

        with mock.patch.object(os, "symlink", side_effect=OSError("symlinks unsupported")):
            with self.assertRaisesRegex(shutil.Error, "symlinks unsupported"):
                self.run_bootstrap(offline=True)

        self.assertEqual(managed_snapshot(self.target), before)
        self.assertTrue(agent.is_symlink())
        self.assertEqual(agent.readlink(), pathlib.Path("../missing-team-template.md"))

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink support")
    def test_team_symlink_survives_rollback_and_interrupted_publication_recovery(self):
        self.run_bootstrap()
        agent = self.target / ".github/agents/team.agent.md"
        agent.symlink_to("../missing-team-template.md")
        link_target = agent.readlink()
        original_publish = bootstrap._publish_output

        def fail_after_agents(target, staging, backup, entry):
            original_publish(target, staging, backup, entry)
            if entry["path"] == ".github/workflows":
                raise OSError("injected failure after agents publication")

        with mock.patch.object(bootstrap, "_publish_output", fail_after_agents):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "previous install was restored"):
                self.run_bootstrap(offline=True)
        self.assertTrue(agent.is_symlink())
        self.assertEqual(agent.readlink(), link_target)

        context = multiprocessing.get_context("fork")
        ready, release, outcomes = context.Event(), context.Event(), context.Queue()
        process = context.Process(
            target=bootstrap_process,
            args=(self.target, ready, release, "after-agent-output", outcomes))
        process.start()
        self.addCleanup(lambda: process.is_alive() and process.kill())
        reached_agents = ready.wait(20)
        if not reached_agents and not process.is_alive():
            self.fail(f"bootstrap exited before publishing agents: {outcomes.get(timeout=2)}")
        self.assertTrue(reached_agents, "bootstrap did not publish the agents directory")
        process.kill()
        process.join(10)

        lock_path = self.target / ".afs-bootstrap.lock"
        lock_path.unlink()
        with bootstrap.bootstrap_lock(self.target):
            bootstrap.recover_interrupted_install(self.target)
        self.assertTrue(agent.is_symlink())
        self.assertEqual(agent.readlink(), link_target)

    @unittest.skipUnless("fork" in multiprocessing.get_all_start_methods(), "requires POSIX process semantics")
    def test_concurrent_process_is_refused_with_lock_owner_pid(self):
        context = multiprocessing.get_context("fork")
        ready, release, outcomes = context.Event(), context.Event(), context.Queue()
        first = context.Process(target=bootstrap_process,
                                args=(self.target, ready, release, "before-publish", outcomes))
        first.start()
        self.addCleanup(lambda: first.is_alive() and first.kill())
        self.assertTrue(ready.wait(20), "first bootstrap did not reach staged publication")

        second_outcomes = context.Queue()
        second = context.Process(target=bootstrap_process,
                                 args=(self.target, context.Event(), context.Event(), None, second_outcomes))
        second.start()
        second.join(20)
        self.assertFalse(second.is_alive(), "competing bootstrap did not exit")
        result = second_outcomes.get(timeout=2)
        self.assertIn("BootstrapLockError", result)
        self.assertIn(str(first.pid), result)

        release.set()
        first.join(20)
        self.assertFalse(first.is_alive(), "first bootstrap did not finish")
        self.assertEqual(outcomes.get(timeout=2), "ok")

    def test_cli_exits_two_when_a_live_lock_exists(self):
        lock = self.target / ".afs-bootstrap.lock"
        lock.write_text(json.dumps({"pid": os.getpid(), "started_at": "now"}) + "\n")
        out = subprocess.run(
            [sys.executable, str(ROOT / "tools/bootstrap.py"), "--target", str(self.target),
             "--profile", str(PROFILE), "--capabilities", str(CAPS), "--offline", "--allow-unreleased"],
            capture_output=True, text=True)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn(str(os.getpid()), out.stderr)
        self.assertTrue(lock.exists())

    @unittest.skipUnless("fork" in multiprocessing.get_all_start_methods(), "requires POSIX process semantics")
    def test_killed_staging_run_preserves_old_install_and_reports_stale_lock(self):
        self.run_bootstrap()
        before = managed_snapshot(self.target)
        context = multiprocessing.get_context("fork")
        ready, release = context.Event(), context.Event()
        process = context.Process(target=bootstrap_process,
                                  args=(self.target, ready, release, "before-publish", context.Queue()))
        process.start()
        self.addCleanup(lambda: process.is_alive() and process.kill())
        self.assertTrue(ready.wait(20), "bootstrap did not finish staging")
        process.kill()
        process.join(10)

        self.assertEqual(managed_snapshot(self.target), before)
        with self.assertRaisesRegex(bootstrap.BootstrapLockError, rf"{process.pid}.*rm -f --.*recover"):
            self.run_bootstrap(offline=True)
        lock_path = self.target / ".afs-bootstrap.lock"
        self.assertTrue(lock_path.exists())
        lock_path.unlink()
        self.run_bootstrap(offline=True)
        self.assertEqual(list(self.target.glob(".afs-bootstrap-txn-*")), [])

    def test_staged_validation_failure_does_not_change_live_outputs(self):
        self.run_bootstrap()
        before = managed_snapshot(self.target)
        with mock.patch.object(bootstrap.check_installed, "check", return_value=(None, ["staged drift"])):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "staged install failed its drift check"):
                self.run_bootstrap(offline=True)
        self.assertEqual(managed_snapshot(self.target), before)
        self.assertEqual(list(self.target.glob(".afs-bootstrap-txn-*")), [])

    def test_invalid_recovery_journal_cannot_escape_target(self):
        protected = self.target.parent / f"{self.target.name}-protected"
        protected.write_text("keep")
        self.addCleanup(protected.unlink)
        transaction = self.target / ".afs-bootstrap-txn-invalid"
        transaction.mkdir()
        outputs = [{"path": rel, "backup": str(i), "had_old": False, "status": "pending"}
                   for i, rel in enumerate(bootstrap.PUBLISH_PATHS)]
        outputs[0]["path"] = "../" + protected.name
        (transaction / bootstrap.TRANSACTION_MARKER).write_text("AI Factory Swarm bootstrap transaction\n")
        (transaction / "transaction.json").write_text(json.dumps({"state": "publishing", "outputs": outputs}))

        with self.assertRaisesRegex(bootstrap.BootstrapError, "invalid interrupted bootstrap journal"):
            self.run_bootstrap(offline=True)
        self.assertEqual(protected.read_text(), "keep")
        self.assertTrue((transaction / "transaction.json").exists())

    def test_unmarked_transaction_directory_is_not_deleted(self):
        transaction = self.target / ".afs-bootstrap-txn-user-data"
        transaction.mkdir()
        content = transaction / "keep.txt"
        content.write_text("not a bootstrap transaction")
        self.run_bootstrap(offline=True)
        self.assertEqual(content.read_text(), "not a bootstrap transaction")

    def test_publication_failure_rolls_back_all_managed_outputs(self):
        self.run_bootstrap()
        before = managed_snapshot(self.target)
        original = getattr(bootstrap, "_publish_output", None)
        count = 0

        def fail_after_one(*args, **kwargs):
            nonlocal count
            if count == 1:
                raise OSError("injected publication failure")
            count += 1
            return original(*args, **kwargs)

        with mock.patch.object(bootstrap, "_publish_output", fail_after_one):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "previous install was restored"):
                self.run_bootstrap(offline=True)
        self.assertEqual(managed_snapshot(self.target), before)

    def test_keyboard_interrupt_during_publication_rolls_back(self):
        self.run_bootstrap()
        before = managed_snapshot(self.target)
        original = bootstrap._publish_output
        interrupted = False

        def interrupt_after_one(*args, **kwargs):
            nonlocal interrupted
            result = original(*args, **kwargs)
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt
            return result

        with mock.patch.object(bootstrap, "_publish_output", interrupt_after_one):
            with self.assertRaises(KeyboardInterrupt):
                self.run_bootstrap(offline=True)
        self.assertEqual(managed_snapshot(self.target), before)

    @unittest.skipUnless("fork" in multiprocessing.get_all_start_methods(), "requires POSIX process semantics")
    def test_killed_publication_is_recovered_before_the_next_install(self):
        self.run_bootstrap()
        before = managed_snapshot(self.target)
        context = multiprocessing.get_context("fork")
        ready, release = context.Event(), context.Event()
        process = context.Process(target=bootstrap_process,
                                  args=(self.target, ready, release, "after-first-output", context.Queue()))
        process.start()
        self.addCleanup(lambda: process.is_alive() and process.kill())
        self.assertTrue(ready.wait(20), "bootstrap did not publish its first output")
        process.kill()
        process.join(10)
        self.assertNotEqual(managed_snapshot(self.target), before)

        (self.target / ".afs-bootstrap.lock").unlink()
        with bootstrap.bootstrap_lock(self.target):
            bootstrap.recover_interrupted_install(self.target)
        self.assertEqual(managed_snapshot(self.target), before)

    def test_rerun_from_the_targets_own_state(self):
        self.run_bootstrap()
        m = self.target / ".migration"
        before = (m / "profile.yaml").read_text()
        bootstrap.bootstrap(self.target, m / "profile.yaml", m / "capabilities.yaml", [])
        self.assertEqual((m / "profile.yaml").read_text(), before)
        out = subprocess.run(["python3", ".migration/harness/tools/validate.py", ".migration"], cwd=self.target,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_check_installed_reports_drift(self):
        self.run_bootstrap()
        (self.target / ".agents/skills/afs-ledger/SKILL.md").write_text("edited")
        (self.target / ".agents/skills/afs-ledger/extra.md").write_text("new")
        (self.target / ".github/agents/afs-auditor.agent.md").unlink()
        out = subprocess.run(["python3", ".migration/harness/tools/check_installed.py"], cwd=self.target,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertIn("edited: .agents/skills/afs-ledger/SKILL.md", out.stdout)
        self.assertIn("unexpected: .agents/skills/afs-ledger/extra.md", out.stdout)
        self.assertIn("missing: .github/agents/afs-auditor.agent.md", out.stdout)

    def test_interpreter_caches_are_not_drift(self):
        self.run_bootstrap()
        cache = self.target / ".migration/harness/tools/__pycache__"
        cache.mkdir()
        (cache / "check_graph.cpython-313.pyc").write_bytes(b"x")
        out = subprocess.run(["python3", ".migration/harness/tools/check_installed.py"], cwd=self.target,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_new_gap_needs_the_issue_flag(self):
        with self.assertRaisesRegex(bootstrap.BootstrapError, "data-migration"):
            self.run_bootstrap(caps=self.caps_with_new_gap())
        self.assertFalse((self.target / ".github").exists())  # refused before writing anything

    def test_new_gap_becomes_an_issue_ref(self):
        log = self.target.parent / f"{self.target.name}-gh.log"
        fake = self.target.parent / f"{self.target.name}-gh"
        fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\n'
                        'case "$2" in */issues) echo https://github.com/martins-vds/ai-factory-pilot-target/issues/42;; '
                        '*/labels) [ "$3" = --paginate ] && echo ready-for-agent;; esac\nexit 0\n')
        fake.chmod(0o755)
        self.addCleanup(lambda: (fake.unlink(), log.unlink()))
        os.environ["AFS_GH"] = str(fake)
        self.addCleanup(os.environ.pop, "AFS_GH")
        r = self.run_bootstrap(caps=self.caps_with_new_gap(), create_gap_issues=True)
        self.assertEqual(r["issues_created"], ["martins-vds/ai-factory-pilot-target#42"])
        caps = yaml.safe_load((self.target / ".migration/capabilities.yaml").read_text())
        gap = [c for c in caps["capabilities"] if c["status"] == "gap"][0]
        self.assertEqual(gap["ticket"], "martins-vds/ai-factory-pilot-target#42")
        calls = log.read_text()
        self.assertIn("labels --method POST -f name=afs:capability-gap", calls)
        self.assertIn("labels/ready-for-agent --method PATCH", calls)
        self.assertIn("-f labels[]=afs:capability-gap", calls)

    def test_profile_must_reference_installed_skills(self):
        doc = yaml.safe_load(PROFILE.read_text())
        doc["skills"]["target"]["patterns"].append("no-such-skill")
        p = self.target.parent / f"{self.target.name}-profile.yaml"
        p.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.addCleanup(p.unlink)
        with self.assertRaisesRegex(bootstrap.BootstrapError, "no-such-skill"):
            bootstrap.bootstrap(self.target, p, CAPS, [])

    def test_stack_pack_cannot_shadow_menu_skill(self):
        lock = json.loads((ROOT / "skills.lock.json").read_text())
        pack = json.loads(DJANGO_PACK.read_text())
        pack["skills"].append(dict(pack["skills"][0], name="tdd"))
        with self.assertRaisesRegex(bootstrap.BootstrapError, "tdd"):
            bootstrap.plan_skills(lock, [pack], offline=False)


if __name__ == "__main__":
    unittest.main()


class SharedTestSetupTest(unittest.TestCase):
    """Bootstrap creates each listed shared test file that doesn't exist, from the stack pack; never overwrites."""

    PACK = {"stack": "x", "shared_test_setup": {"tests/conftest.py": "import pytest\n# isolation\n"}}

    def test_a_missing_listed_file_is_created_and_an_existing_one_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            profile = {"target": {"shared_test_files": ["tests/conftest.py"]}}
            notes = bootstrap.scaffold_shared_test_setup(d, profile, [self.PACK])
            created = pathlib.Path(d, "tests/conftest.py")
            self.assertEqual(created.read_text(), "import pytest\n# isolation\n")
            self.assertEqual(len(notes), 1)
            created.write_text("# the project's own\n")
            self.assertEqual(bootstrap.scaffold_shared_test_setup(d, profile, [self.PACK]), [])
            self.assertEqual(created.read_text(), "# the project's own\n")

    def test_nothing_is_created_unless_the_profile_lists_it_and_the_pack_has_a_template(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(bootstrap.scaffold_shared_test_setup(d, {"target": {}}, [self.PACK]), [])
            self.assertEqual(bootstrap.scaffold_shared_test_setup(
                d, {"target": {"shared_test_files": ["tests/other.py"]}}, [self.PACK]), [])
            self.assertFalse(pathlib.Path(d, "tests").exists())

    def test_the_django_pack_ships_the_isolation_fixture(self):
        pack = json.loads(DJANGO_PACK.read_text())
        self.assertIn("django_db_serialized_rollback", pack["shared_test_setup"]["tests/conftest.py"])


class SharedTestSetupFormatTest(unittest.TestCase):
    """The template lands in a target's tree, where the idiom gate formats and lints everything (eval b3a-r1:
    an unformatted template failed every synthetic Migrator's Gates on a file the agent never touched)."""

    @unittest.skipUnless(shutil.which("ruff"), "ruff not installed")
    def test_every_template_is_ruff_clean_at_line_length_88_with_single_quotes(self):
        pack = json.loads(DJANGO_PACK.read_text())
        for rel, text in pack.get("shared_test_setup", {}).items():
            with tempfile.TemporaryDirectory() as d:
                (pathlib.Path(d) / "pyproject.toml").write_text(
                    '[tool.ruff]\nline-length = 88\n[tool.ruff.format]\nquote-style = "single"\n')
                f = pathlib.Path(d) / "check.py"
                f.write_text(text)
                for cmd in (["ruff", "format", "--check", str(f)], ["ruff", "check", str(f)]):
                    r = subprocess.run(cmd, cwd=d, capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f"{rel}: {' '.join(cmd[:2])}\n{r.stdout}{r.stderr}")


class StackPackSelectionTest(unittest.TestCase):
    """ADR-0100: packs compose by side and are selected from the profile's declared stacks."""

    def write(self, d, name, **pack):
        pathlib.Path(d, f"{name}.json").write_text(json.dumps(dict({"stack": name, "skills": []}, **pack)))

    def test_language_and_framework_packs_follow_the_declared_stacks_and_sides(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, "dotnet", layer="language", matches={"source": ["net-framework-*"], "target": ["dotnet-*"]})
            self.write(d, "aspnet-mvc5", layer="framework", matches={"source": ["aspnet-mvc-5"]},
                       graph={"enrich": {"source": ["aspnet-mvc"]}})
            self.write(d, "django", layer="framework", matches={"source": ["django-*"], "target": ["django-*"]})
            profile = {"source": {"stacks": ["net-framework-4.8", "aspnet-mvc-5", "ef-6"]},
                       "target": {"stacks": {"backend": ["dotnet-11", "azure-functions-4"]}}}
            packs, unmatched = bootstrap.select_packs(profile, d)
            self.assertEqual([(p["stack"], p["_sides"]) for p in packs],
                             [("dotnet", ["source", "target"]), ("aspnet-mvc5", ["source"])], "language first")
            self.assertEqual(unmatched, {"source": ["ef-6"], "target": ["azure-functions-4"]})

    def test_a_bridge_needs_every_side_and_a_named_skill_selects_a_pack_for_its_skills(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, "ora-pg", layer="bridge", matches={"source": ["oracle*"], "target": ["postgresql-*"]},
                       skills=[{"name": "ora-skill"}])
            only_target = {"source": {"stacks": ["h2-2.2"]}, "target": {"stacks": ["postgresql-17"]}}
            self.assertEqual(bootstrap.select_packs(only_target, d)[0], [])
            both = {"source": {"stacks": ["oracle-db"]}, "target": {"stacks": ["postgresql-17"]}}
            self.assertEqual(bootstrap.select_packs(both, d)[0][0]["_sides"], ["source", "target"])
            named = dict(only_target, skills={"specialists": {"data": ["ora-skill"]}})
            (pack,), _ = bootstrap.select_packs(named, d)
            self.assertEqual(pack["_sides"], [], "skills only: its graph block doesn't apply")

    def test_a_pack_applies_its_graph_only_on_the_sides_it_was_selected_for(self):
        pack = {"graph": {"enrich": {"source": ["django"], "target": ["django"]},
                          "require": {"source": {"nodes": ["page"]}, "target": {"nodes": ["table"]}}},
                "_sides": ["target"]}
        self.assertEqual(bootstrap.pack_graph(pack), {"enrich": {"target": ["django"]},
                                                      "require": {"target": {"nodes": ["table"]}}})

    def test_two_packs_with_different_shared_test_files_stop_bootstrap(self):
        with tempfile.TemporaryDirectory() as d:
            profile = {"target": {"shared_test_files": ["tests/conftest.py"]}}
            a = {"stack": "a", "shared_test_setup": {"tests/conftest.py": "a\n"}}
            b = {"stack": "b", "shared_test_setup": {"tests/conftest.py": "b\n"}}
            with self.assertRaisesRegex(bootstrap.BootstrapError, "disagree on shared test file"):
                bootstrap.scaffold_shared_test_setup(d, profile, [a, b])

    def test_the_harness_packs_select_the_same_skills_the_pair_pack_installed(self):
        """The split of java-to-django.json changes no install: the synthetic and pilot profiles get the same
        fifteen stack skills."""
        import yaml as _yaml
        pair = {"java-docs", "java-junit", "django-patterns", "django-security", "django-tdd",
                "django-verification", "django-celery", "pytest-coverage", "python-performance-optimization",
                "reviewing-oracle-to-postgres-migration", "migrating-oracle-to-postgres-stored-procedures",
                "planning-oracle-to-postgres-migration-integration-testing",
                "creating-oracle-to-postgres-migration-bug-report", "postgresql-code-review",
                "postgresql-optimization"}
        packs, _ = bootstrap.select_packs(_yaml.safe_load(PROFILE.read_text()))
        got = {s["name"] for p in packs for s in p["skills"]}
        self.assertLessEqual(got, pair)
        self.assertLessEqual(pair, {s["name"] for p in (json.loads(f.read_text()) for f in (ROOT / "stacks").glob("*.json"))
                                    for s in p["skills"]}, "the split kept every pair-pack skill")
        enrich = {}
        for p in packs:
            for side, names in bootstrap.pack_graph(p)["enrich"].items():
                enrich.setdefault(side, []).extend(names)
        self.assertEqual(enrich, {"source": ["java-ee"], "target": ["django"]})


class StackGapTest(unittest.TestCase):
    """ADR-0100: a declared stack no pack matches or covers must be named in the checklist."""

    def test_covered_stacks_are_matched_only_when_their_pack_is_selected(self):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "dotnet.json").write_text(json.dumps({
                "stack": "dotnet", "layer": "language", "skills": [],
                "matches": {"source": ["net-framework-*"]}, "covers": ["nuget*", "msbuild*"]}))
            profile = {"source": {"stacks": ["net-framework-4.8", "nuget", "ef-6"]},
                       "target": {"stacks": ["nuget"]}}
            _, unmatched = bootstrap.select_packs(profile, d)
            self.assertEqual(unmatched, {"source": ["ef-6"], "target": ["nuget"]},
                             "nuget is covered on the source side, where dotnet was selected")

    def test_an_unmatched_stack_needs_a_stack_pack_entry(self):
        unmatched = {"source": ["ef-6"], "target": ["azure-functions-4"]}
        with self.assertRaisesRegex(bootstrap.BootstrapError, r"source: ef-6\n  target: azure-functions-4"):
            bootstrap.check_stack_gaps(unmatched, {"capabilities": []})
        caps = {"capabilities": [
            {"id": "stack-pack", "applies_to": "source", "status": "not-applicable", "stacks": ["EF-6"]},
            {"id": "stack-pack", "applies_to": "target", "status": "gap", "ticket": "new",
             "stacks": ["azure-functions-4"]}]}
        bootstrap.check_stack_gaps(unmatched, caps)

    def test_the_checklist_schema_takes_a_stack_pack_entry(self):
        import jsonschema
        schema = json.loads((ROOT / "schemas/capabilities.schema.json").read_text())
        entry = {"id": "stack-pack", "applies_to": "target", "status": "gap", "ticket": "o/r#1",
                 "stacks": ["azure-functions-4"]}
        doc = {"harness_version": "0.2.0", "checked_at": "2026-12-22T00:00:00Z",
               "characterization": {"legacy_environment": "unknown", "source_builds": "unknown", "tier": "B"},
               "capabilities": [entry]}
        self.assertEqual(list(jsonschema.Draft202012Validator(schema).iter_errors(doc)), [])



class DotnetPackTest(unittest.TestCase):
    """M7: the dotnet language pack pins its tools and says when a target has code."""

    def test_the_code_marker_comes_from_the_most_specific_pack(self):
        dj = {"stack": "django", "layer": "framework", "project_marker": "manage.py", "_sides": ["target"]}
        dn = {"stack": "dotnet", "layer": "language", "project_marker": "**/*.csproj", "_sides": ["source", "target"]}
        self.assertEqual(bootstrap.project_marker([dn, dj]), "manage.py", "a framework's marker first")
        self.assertEqual(bootstrap.project_marker([dn]), "**/*.csproj")
        self.assertEqual(bootstrap.project_marker([dict(dn, _sides=["source"])]), "manage.py", "target side only")
        self.assertEqual(bootstrap.project_marker([]), "manage.py")

    def test_a_net_profile_selects_the_dotnet_pack_and_its_tools_reach_the_session_pins(self):
        profile = {"source": {"stacks": ["net-framework-4.8", "aspnet-mvc-5"]},
                   "target": {"stacks": {"backend": ["dotnet-11", "azure-functions-4"]}}}
        packs, unmatched = bootstrap.select_packs(profile)
        self.assertEqual([(p["stack"], p["_sides"]) for p in packs],
                         [("dotnet", ["source", "target"]), ("aspnet-mvc5", ["source"]), ("azure-functions", ["target"]),
                          ("mvc5-to-functions", ["source", "target"])])   # the bridge: both sides declared
        self.assertEqual(unmatched, {"source": [], "target": []})
        lock = json.loads((ROOT / "skills.lock.json").read_text())
        pins = json.loads(bootstrap.session_pins(lock, profile, packs))
        self.assertEqual([t["name"] for t in pins["dotnet_tools"]], ["crap4csharp", "dotnet-stryker"])
        self.assertEqual(pins["source_build_outputs"], ["bin/", "obj/", "packages/"])
        self.assertEqual(bootstrap.project_marker(packs), "**/*.csproj")

    def test_check_lock_rejects_an_unpinned_dotnet_tool(self):
        import check_lock
        pack = json.loads((ROOT / "stacks/dotnet.json").read_text())
        self.assertEqual(check_lock.pack_shape_errors(pack), [])
        pack["dotnet_tools"][1]["nuget"].pop("version")
        pack["dotnet_tools"][0]["source"]["commit"] = "main"
        errors = check_lock.pack_shape_errors(pack)
        self.assertTrue(any("nuget needs package_id and version" in e for e in errors), errors)
        self.assertTrue(any("40-char commit" in e for e in errors), errors)


class SourceSymlinkIgnoreTest(unittest.TestCase):
    def test_a_symlinked_source_is_ignored_too(self):
        """M7 #187: an Auditor's dedicated worktree linked .source; `.source/` matches only a directory."""
        import subprocess as _sp
        import tempfile as _tf
        d = pathlib.Path(_tf.mkdtemp())
        _sp.run(["git", "init", "-q", str(d)], check=True)
        bootstrap.merge_gitignore(d)
        (d / "real").mkdir()
        (d / ".source").symlink_to(d / "real")
        self.assertEqual(_sp.run(["git", "-C", str(d), "check-ignore", "-q", ".source"]).returncode, 0)


class InstalledToolsTest(unittest.TestCase):
    def test_every_afs_tool_is_installed_or_declared_harness_only(self):
        """M7 #195: afs-worktree was added to tools/ and named in a skill, but HARNESS_TOOLS didn't list it, so the
        re-pin didn't install it and the next session would have looked for a missing tool."""
        names = {p.name for p in (ROOT / "tools").glob("afs-*")}
        missing = sorted(names - set(bootstrap.HARNESS_TOOLS) - bootstrap.HARNESS_ONLY)
        self.assertEqual(missing, [], "add each to HARNESS_TOOLS, or to HARNESS_ONLY if targets never run it")


class InstalledImportsTest(unittest.TestCase):
    def test_every_local_module_an_installed_tool_imports_is_installed(self):
        """WSL review of #415: the afs-* guard misses a helper module (afs_trace.py, owned_files.py) that an installed
        tool imports but HARNESS_TOOLS doesn't list."""
        import ast
        tools = ROOT / "tools"
        local = {p.stem for p in tools.glob("*.py")}
        installed = set(bootstrap.HARNESS_TOOLS)
        missing = {}
        for name in installed:
            path = tools / name
            if not path.is_file() or path.suffix not in ("", ".py"):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else []
                for mod in mods:
                    top = mod.split(".")[0]
                    if top in local and f"{top}.py" not in installed:
                        missing.setdefault(f"{top}.py", set()).add(name)
        self.assertEqual({k: sorted(v) for k, v in missing.items()}, {},
                         "add each module to HARNESS_TOOLS (or stop importing it from an installed tool)")
