"""ADR-0080 drills for afs-worker, against an in-memory tracker: claim, race, lease, delivery."""
import datetime as dt
import importlib.machinery
import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
loader = importlib.machinery.SourceFileLoader("afs_worker", str(ROOT / "tools/afs-worker"))
aw = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_worker", loader))
loader.exec_module(aw)

T0 = dt.datetime(2026, 12, 18, 21, 0, tzinfo=dt.timezone.utc)
BODY = "**Ticket:** `HM-07`. **Role:** `afs-migrator`. **Base branch:** `main`.\n\nDo the thing."


class FakeTracker:
    """One repo's issues, labels with their `labeled` times, branches, files and PRs."""

    def __init__(self, clock):
        self.clock, self.issues, self.at, self.branches, self.files, self.pulls = clock, {}, {}, set(), set(), {}
        self.deleted_labels, self.calls = [], []

    def add_issue(self, number, labels=(aw.LOCAL,), body=BODY):
        self.issues[number] = {"number": number, "body": body, "labels": list(labels)}
        self.at[number] = {}

    def candidates(self, repo):
        return [{"number": n, "body": i["body"], "labels": [{"name": l} for l in i["labels"]]}
                for n, i in sorted(self.issues.items()) if aw.LOCAL in i["labels"]]

    def labels(self, repo, n):
        return list(self.issues[n]["labels"])

    def add_labels(self, repo, n, names):
        self.calls.append(("add", n, tuple(names)))
        for name in names:
            if name not in self.issues[n]["labels"]:
                self.issues[n]["labels"].append(name)
            self.at[n][name] = self.clock().strftime("%Y-%m-%dT%H:%M:%SZ")

    def remove_label(self, repo, n, name, delete=False):
        self.calls.append(("remove", n, name))
        if name in self.issues[n]["labels"]:
            self.issues[n]["labels"].remove(name)
        if delete:
            self.deleted_labels.append(name)

    def labeled_at(self, repo, n):
        return dict(self.at[n])

    def pulls_for(self, repo, branch):
        return self.pulls.get(branch, [])

    def branch_exists(self, repo, branch):
        return branch in self.branches

    def open_pull(self, repo, branch, base, title, body):
        pr = {"number": 900 + len(self.pulls), "head": branch, "base": base}
        self.pulls.setdefault(branch, []).append(pr)
        return pr

    def file_on_branch(self, repo, path, branch):
        return (branch, path) in self.files

    def max_parallel_workers(self, repo):
        return 3

    def default_branch(self, repo):
        return "main"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def config(**over):
    cfg = dict(aw.DEFAULTS, worker_id="wsl-a", targets=["o/r"])
    cfg.update(over)
    return cfg


def worker(tracker, clock, runner, worker_id="wsl-a", **over):
    return aw.Worker(config(worker_id=worker_id, **over), tracker=tracker, runner=runner, clock=clock,
                     log=lambda *_: None, sleep=lambda *_: None)


class LeaseTest(unittest.TestCase):
    def test_a_lease_label_round_trips_and_fits_githubs_limit(self):
        name = aw.lease_label("wsl-vinny-laptop-0001", T0)
        self.assertLessEqual(len(name), 50)
        self.assertIsNone(aw.parse_lease(name), "a worker id over 20 characters isn't a lease")
        name = aw.lease_label("wsl-vinny-1", T0)
        self.assertEqual(aw.parse_lease(name), ("wsl-vinny-1", T0))
        self.assertLessEqual(len(aw.lease_label("a" * 20, T0)), 50)

    def test_the_earliest_labeled_event_wins_and_ties_go_to_the_lower_id(self):
        a, b = aw.lease_label("wsl-b", T0), aw.lease_label("wsl-a", T0)
        self.assertEqual(aw.winner([a, b], {a: "2026-12-18T21:00:01Z", b: "2026-12-18T21:00:02Z"}), a)
        self.assertEqual(aw.winner([a, b], {a: "2026-12-18T21:00:01Z", b: "2026-12-18T21:00:01Z"}), b)
        self.assertEqual(aw.winner([a, b], {b: "2026-12-18T21:00:05Z"}), b, "a label with no event yet sorts last")

    def test_the_issue_declares_ticket_role_and_base(self):
        self.assertEqual(aw.parse_ticket(BODY), ("HM-07", "afs-migrator", "main"))
        self.assertEqual(aw.parse_ticket("**Role:** `afs-planner`, ticket `SY-09`. go"), ("SY-09", "afs-planner", None))
        self.assertEqual(aw.parse_ticket("no header"), (None, None, None))


class ClaimTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.t = FakeTracker(self.clock)
        self.t.add_issue(7)

    def test_two_workers_racing_for_one_ticket_resolve_the_same_way(self):
        a = worker(self.t, self.clock, runner=None, worker_id="wsl-a")
        b = worker(self.t, self.clock, runner=None, worker_id="wsl-b")
        lease_b = aw.lease_label("wsl-b", T0 + dt.timedelta(minutes=30))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, lease_b])          # b got there first
        self.clock.t = T0 + dt.timedelta(seconds=1)
        self.assertIsNone(a.claim("o/r", 7))
        self.assertEqual([l for l in self.t.labels("o/r", 7) if aw.parse_lease(l)], [lease_b])
        self.assertIn(aw.CLAIMED, self.t.labels("o/r", 7))

    def test_a_lease_past_its_expiry_is_cleared_and_the_ticket_is_free_again(self):
        dead = aw.lease_label("wsl-dead", T0 - dt.timedelta(minutes=1))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, dead])
        w = worker(self.t, self.clock, runner=None)
        left = w.reap("o/r", 7, self.t.labels("o/r", 7))
        self.assertEqual(left, [aw.LOCAL])
        self.assertIn(dead, self.t.deleted_labels, "a removed lease label is deleted from the repo")

    def test_a_live_lease_is_left_alone(self):
        live = aw.lease_label("wsl-b", T0 + dt.timedelta(minutes=10))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, live])
        w = worker(self.t, self.clock, runner=None)
        self.assertEqual(sorted(w.reap("o/r", 7, self.t.labels("o/r", 7))), sorted([aw.LOCAL, aw.CLAIMED, live]))

    def test_renewal_adds_the_new_lease_before_removing_the_old(self):
        w = worker(self.t, self.clock, runner=None)
        old = w.claim("o/r", 7)
        self.clock.t = T0 + dt.timedelta(minutes=10)
        self.t.calls.clear()
        new = w.renew("o/r", 7, old)
        self.assertEqual([c[0] for c in self.t.calls], ["add", "remove"])
        self.assertEqual([l for l in self.t.labels("o/r", 7) if aw.parse_lease(l)], [new])


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.t = FakeTracker(self.clock)
        self.t.add_issue(7)

    def run_session(self, runner):
        w = worker(self.t, self.clock, runner=runner)
        lease = w.claim("o/r", 7)
        issue = self.t.candidates("o/r")[0]
        return w.session("o/r", issue, lease)

    def pushed_and_opened(self, *a):
        self.t.branches.add("local/HM-07")
        self.t.open_pull("o/r", "local/HM-07", "main", "t", "b")
        return "ok"

    def test_a_session_that_pushes_and_opens_its_pr_is_delivered(self):
        final, problems = self.run_session(self.pushed_and_opened)
        self.assertEqual((final, problems), (aw.DELIVERED, []))
        labels = self.t.labels("o/r", 7)
        self.assertIn(aw.DELIVERED, labels)
        self.assertNotIn(aw.CLAIMED, labels)
        self.assertFalse([l for l in labels if aw.parse_lease(l)])

    def test_a_pushed_branch_without_a_pr_gets_one_from_the_worker(self):
        def pushed_only(*a):
            self.t.branches.add("local/HM-07")
            return "ok"
        final, problems = self.run_session(pushed_only)
        self.assertEqual(final, aw.DELIVERED)
        self.assertEqual(len(self.t.pulls["local/HM-07"]), 1)

    def test_an_agent_that_touches_the_lease_labels_fails_into_handoff(self):
        def meddler(*a):
            self.pushed_and_opened()
            for l in [l for l in self.t.labels("o/r", 7) if aw.parse_lease(l)]:
                self.t.remove_label("o/r", 7, l)
            return "ok"
        final, problems = self.run_session(meddler)
        self.assertEqual(final, aw.HANDOFF)
        self.assertIn("lease label was removed", problems[0])

    def test_a_session_ending_in_a_handoff_is_labelled_handoff(self):
        def handed_off(*a):
            self.pushed_and_opened()
            self.t.files.add(("local/HM-07", ".migration/handoffs/HM-07.md"))
            return "ok"
        self.assertEqual(self.run_session(handed_off)[0], aw.HANDOFF)

    def test_a_session_that_pushes_nothing_or_crashes_is_a_handoff_not_a_dead_worker(self):
        self.assertEqual(self.run_session(lambda *a: "exit 2")[0], aw.HANDOFF)
        self.t.add_issue(8)
        self.t.issues.pop(7)

        def crash(*a):
            raise RuntimeError("clone failed")
        w = worker(self.t, self.clock, runner=crash)
        lease = w.claim("o/r", 8)
        final, problems = w.session("o/r", self.t.candidates("o/r")[0], lease)
        self.assertEqual(final, aw.HANDOFF)

    def test_a_timed_out_session_leaves_its_lease_to_lapse(self):
        self.assertEqual(self.run_session(lambda *a: "timeout"), ("lapsed", []))


class PollTest(unittest.TestCase):
    def test_a_poll_starts_at_most_max_parallel_and_skips_claimed_or_finished_tickets(self):
        clock = Clock(T0)
        t = FakeTracker(clock)
        for n in range(1, 6):
            t.add_issue(n)
        t.issues[2]["labels"].append(aw.DELIVERED)
        t.issues[3]["labels"].append(aw.HANDOFF)
        t.add_issue(9, body="no ticket header here")
        done = []
        w = worker(t, clock, runner=lambda repo, issue, *a: done.append(issue["number"]) or "exit 1", max_parallel=2)
        started = w.poll_once(wait=True)
        self.assertEqual([n for _, n in started], [1, 4])
        self.assertEqual(sorted(done), [1, 4])


class PreflightTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.none = self.tmp / "no-agents"

    def test_a_personal_afs_agent_that_would_replace_the_targets_agent_stops_the_machine(self):
        # Copilot CLI uses a user-level agent over the repository's when the ids match.
        which = lambda c: c
        agents = self.tmp / "agents"
        agents.mkdir()
        (agents / "my-helper.agent.md").write_text("x")
        self.assertEqual(aw.preflight(config(), which=which, version=lambda c: (0, 11, 1), agents_dir=agents), [])
        (agents / "afs-migrator.agent.md").write_text("x")
        problems = aw.preflight(config(), which=which, version=lambda c: (0, 11, 1), agents_dir=agents)
        self.assertTrue(any("afs-migrator.agent.md" in p for p in problems))

    def test_the_session_runs_only_as_one_of_the_targets_own_agents(self):
        ws = self.tmp / "clone"
        (ws / ".github/agents").mkdir(parents=True)
        (ws / ".github/agents/afs-migrator.agent.md").write_text("x")
        self.assertIsNone(aw.agent_problem(ws, "afs-migrator"))
        self.assertIn("no .github/agents/afs-verifier.agent.md", aw.agent_problem(ws, "afs-verifier"))
        self.assertIn("declares no role", aw.agent_problem(ws, None))

    def test_the_default_command_uses_only_documented_copilot_options(self):
        # GitHub's Copilot CLI command reference: --sandbox, --agent=AGENT, --allow-all-tools, --no-ask-user,
        # --log-dir=DIRECTORY, -p PROMPT. An undocumented option here would be an assumption.
        documented = {"--sandbox", "--agent", "--allow-all-tools", "--no-ask-user", "--log-dir", "-p"}
        cmd = aw.DEFAULTS["agent_command"]
        self.assertEqual(cmd[0], "copilot")
        options = {part.split("=")[0] for part in cmd[1:] if part.startswith("-")}
        self.assertEqual(options, documented)
        self.assertEqual(cmd[-2:], ["-p", "{prompt}"])

    def test_a_machine_that_cannot_sandbox_never_claims(self):
        cfg = config()
        present = {"bwrap", "slirp4netns", "copilot", "gh", "git"}
        which = lambda c: c if c in present else None
        self.assertEqual(aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1), agents_dir=self.none), [])
        self.assertTrue(any("bubblewrap" in p for p in aw.preflight(cfg, which=which, version=lambda c: (0, 4, 0))))
        present.discard("slirp4netns")
        self.assertTrue(any("slirp4netns" in p for p in aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1))))
        self.assertTrue(any("worker_id" in p for p in aw.preflight(config(worker_id="Bad ID"), which=which,
                                                                  version=lambda c: (0, 11, 1))))


class ConfigureTest(unittest.TestCase):
    """Setup settles every setting: given wins; else asked (Enter keeps the bracketed value) or, unattended, kept
    or defaulted. The default worker id is the hostname, made valid."""

    def setUp(self):
        import tempfile
        self.path = pathlib.Path(tempfile.mkdtemp()) / "config.yaml"

    def run_configure(self, given=None, answers=None, hostname="DESKTOP-AB12CD_Vinny.Home.Example"):
        asked, said = [], []
        replies = list(answers or [])

        def ask(q):
            asked.append(q)
            return replies.pop(0) if replies else ""
        cfg = aw.configure(self.path, given or {}, interactive=answers is not None, ask=ask, say=said.append,
                           hostname=hostname)
        return cfg, asked, said

    def test_the_default_worker_id_is_the_hostname_made_valid(self):
        self.assertEqual(aw.default_worker_id("DESKTOP-AB12CD_Vinny.Home.Example"), "desktop-ab12cd-vinny")
        self.assertEqual(aw.default_worker_id("--Lab__Box--"), "lab-box")
        self.assertEqual(aw.default_worker_id("___"), "afs-worker")
        self.assertTrue(aw.WORKER_ID.match(aw.default_worker_id()))

    def test_unattended_without_settings_takes_every_default_and_writes_a_loadable_config(self):
        cfg, asked, _ = self.run_configure()
        self.assertEqual(asked, [])
        self.assertEqual(cfg["worker_id"], "desktop-ab12cd-vinny")
        self.assertEqual(cfg["targets"], [])
        for key in ("work_root", "max_parallel", "interval", "lease_minutes", "session_minutes", "sandbox"):
            self.assertEqual(cfg[key], aw.DEFAULTS[key])
        loaded = aw.load_config(str(self.path))
        self.assertEqual({k: loaded[k] for k in cfg}, cfg)
        self.assertEqual(loaded["agent_command"], aw.DEFAULTS["agent_command"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_given_settings_win_and_a_later_unattended_run_keeps_them(self):
        self.run_configure({"worker_id": "wsl-a", "targets": ["o/r", "o/s"], "max_parallel": "2",
                            "work_root": "/srv/afs", "sandbox": "sbx"})
        cfg, _, _ = self.run_configure({"interval": "30"})
        self.assertEqual((cfg["worker_id"], cfg["targets"], cfg["max_parallel"], cfg["work_root"], cfg["sandbox"],
                          cfg["interval"]), ("wsl-a", ["o/r", "o/s"], 2, "/srv/afs", "sbx", 30))

    def test_an_invalid_given_setting_stops_with_what_to_use(self):
        for given, words in [({"worker_id": "My Box"}, "1-20 characters"), ({"targets": ["nope"]}, "OWNER/REPO"),
                             ({"max_parallel": "0"}, "at least 1"), ({"lease_minutes": "2"}, "at least 6"),
                             ({"sandbox": "docker"}, "copilot")]:
            with self.assertRaises(SystemExit) as e:
                self.run_configure(given)
            self.assertIn(words, str(e.exception))

    def test_interactive_enter_keeps_each_bracketed_value(self):
        cfg, asked, _ = self.run_configure(answers=[])
        self.assertEqual(len(asked), len(aw.SETTINGS))
        self.assertEqual(asked[0], "Worker ID [desktop-ab12cd-vinny]: ")
        self.assertIn("[none]", asked[1])
        self.assertEqual(cfg["worker_id"], "desktop-ab12cd-vinny")
        # rerun: the brackets now show what's configured
        self.run_configure({"worker_id": "wsl-b", "targets": ["o/r"]})
        cfg, asked, _ = self.run_configure(answers=[])
        self.assertEqual(asked[0], "Worker ID [wsl-b]: ")
        self.assertIn("[o/r]", asked[1])
        self.assertEqual((cfg["worker_id"], cfg["targets"]), ("wsl-b", ["o/r"]))

    def test_interactive_asks_again_until_an_answer_is_valid_and_skips_what_was_given(self):
        cfg, asked, said = self.run_configure(
            {"sandbox": "copilot"},
            answers=["My Box", "wsl-vinny-1", "nope", "martins-vds/a, martins-vds/b", "", "five", "2"])
        self.assertEqual(cfg["worker_id"], "wsl-vinny-1")
        self.assertEqual(cfg["targets"], ["martins-vds/a", "martins-vds/b"])
        self.assertEqual(cfg["max_parallel"], 2)
        self.assertEqual(len(said), 3)
        self.assertFalse(any(q.startswith("Sandbox") for q in asked))

    def test_a_hand_set_agent_command_survives_reconfiguring(self):
        self.path.write_text('worker_id: wsl-a\nagent_command: [mycli, "{prompt}"]\n')
        cfg, _, _ = self.run_configure()
        self.assertEqual(cfg["agent_command"], ["mycli", "{prompt}"])
        self.assertEqual(aw.load_config(str(self.path))["agent_command"], ["mycli", "{prompt}"])

    def test_setting_options_belong_to_configure(self):
        with self.assertRaises(SystemExit):
            aw.main(["check", "--config", str(self.path), "--worker-id", "wsl-a"])


if __name__ == "__main__":
    unittest.main()
