"""ADR-0080 drills for afs-worker, against an in-memory tracker: claim, race, lease, delivery."""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import tempfile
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
        self.heads, self.changes = {}, {}

    def add_issue(self, number, labels=(aw.LOCAL,), body=BODY):
        self.issues[number] = {"number": number, "body": body, "labels": list(labels)}
        self.at[number] = {}

    def candidates(self, repo, label=aw.LOCAL):
        return [{"number": n, "body": i["body"], "labels": [{"name": l} for l in i["labels"]]}
                for n, i in sorted(self.issues.items()) if label in i["labels"] and i.get("state", "open") == "open"]

    def labels(self, repo, n):
        return list(self.issues[n]["labels"])

    def issue(self, repo, n):
        i = self.issues[n]
        return {"number": n, "state": i.get("state", "open"), "body": i["body"],
                "labels": [{"name": l} for l in i["labels"]]}

    def clone_command(self, repo, path):
        return ["true"]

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
            self.delete_label(repo, name)

    def delete_label(self, repo, name):
        """As GitHub does: deleting a repository label takes it off every issue."""
        self.deleted_labels.append(name)
        for i in self.issues.values():
            if name in i["labels"]:
                i["labels"].remove(name)

    def repo_labels(self, repo):
        return sorted({l for i in self.issues.values() for l in i["labels"]} | set(getattr(self, "extra_labels", ())))

    def comment(self, repo, n, body):
        self.calls.append(("comment", n, body))

    def labeled_at(self, repo, n):
        return dict(self.at[n])

    def pulls_for(self, repo, branch):
        return self.pulls.get(branch, [])

    def branch_exists(self, repo, branch):
        return branch in self.branches

    def branch_sha(self, repo, branch):
        return self.heads.get(branch) if branch in self.branches else None

    def changed_files(self, repo, a, b):
        return list(self.changes.get((a, b), []))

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


class FakeProcs:
    """A process table: launch gives (pid, start); end() makes a session exit, writing its result as run_session does."""

    def __init__(self):
        self.running, self.next, self.launched, self.stopped = {}, 100, [], []

    def launch(self, argv, cwd, log):
        pid, self.next = self.next, self.next + 1
        self.running[pid] = f"t{pid}"
        self.launched.append(argv)
        return pid, self.running[pid]

    def alive(self, pid, start):
        return start is not None and self.running.get(pid) == start

    def stop(self, pid, start, grace=10, token=None):
        if self.alive(pid, start):
            del self.running[pid]
            self.stopped.append(pid)

    def end(self, rec, outcome="ok"):
        self.running.pop(rec["pid"], None)
        if outcome is not None:
            aw.write_json(pathlib.Path(rec["logs"]) / "result.json", {"outcome": outcome})


def worker(tracker, clock, procs=None, worker_id="wsl-a", tmp=None, log=None, **over):
    import tempfile
    tmp = pathlib.Path(tmp or tempfile.mkdtemp())
    return aw.Worker(config(worker_id=worker_id, work_root=str(tmp / "work"), state_dir=str(tmp / "sessions"), **over),
                     tracker=tracker, procs=procs or FakeProcs(), clock=clock, log=log or (lambda *_: None),
                     sleep=lambda *_: None)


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
        # M7: published tickets carry no header line, only an `<ID>:` title (adopt#77)
        self.assertEqual(aw.parse_ticket("## Parent\n#71", "ABW-306: Tighten the spec"), ("ABW-306", None, None))
        self.assertEqual(aw.parse_ticket("x", "Tighten the spec"), (None, None, None))
        self.assertEqual(aw.parse_ticket("**Ticket:** `HM-1`", "ABW-306: t")[0], "HM-1")     # the body still wins

    def test_the_session_folder_is_allowed_unless_paths_already_are(self):
        # M7 adopt#83: in an untrusted folder the CLI denied awk's `/^sha:/{print $2}` as a path
        cmd = aw.with_session_dir(["copilot", "--agent=x", "--allow-all-tools", "-p", "go"], "/w/s")
        self.assertEqual(cmd[:2], ["copilot", "--add-dir=/w/s"])
        self.assertEqual(aw.with_session_dir(["copilot", "--allow-all-paths", "-p", "go"], "/w/s"),
                         ["copilot", "--allow-all-paths", "-p", "go"])
        self.assertEqual(aw.with_session_dir(["copilot", "--add-dir", "/x", "-p", "go"], "/w/s")[1:3], ["--add-dir", "/x"])
        self.assertEqual(aw.with_session_dir(["my-agent", "-p", "go"], "/w/s"), ["my-agent", "-p", "go"])

    def test_hooks_ran_reads_the_hooks_own_records(self):
        import time as _t
        with tempfile.TemporaryDirectory() as d:
            start = _t.time() - 5
            self.assertFalse(aw.hooks_ran(d, start))                       # PR #97: no cost, no finish check
            rec = pathlib.Path(d, ".migration/evidence/finish-check")
            rec.mkdir(parents=True)
            (rec / "s1.json").write_text("[]")
            self.assertTrue(aw.hooks_ran(d, start))
            self.assertFalse(aw.hooks_ran(d, _t.time() + 60))              # an older record doesn't count

    def test_a_title_tickets_role_comes_from_the_plan(self):
        with tempfile.TemporaryDirectory() as d:
            plan = pathlib.Path(d, ".migration/plan")
            plan.mkdir(parents=True)
            (plan / "w.tickets.yaml").write_text("slice: w\ntickets:\n  - id: ABW-306\n    role: afs-characterizer\n"
                                                 "    files: [x]\n    blocked_by: []\n")
            self.assertEqual(aw.planned_role(d, "ABW-306"), "afs-characterizer")
            self.assertIsNone(aw.planned_role(d, "ABW-999"))


class ClaimTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.t = FakeTracker(self.clock)
        self.t.add_issue(7)

    def test_two_workers_racing_for_one_ticket_resolve_the_same_way(self):
        a = worker(self.t, self.clock, worker_id="wsl-a")
        lease_b = aw.lease_label("wsl-b", T0 + dt.timedelta(minutes=30))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, lease_b])          # b got there first
        self.clock.t = T0 + dt.timedelta(seconds=1)
        self.assertIsNone(a.claim("o/r", 7))
        self.assertEqual([l for l in self.t.labels("o/r", 7) if aw.parse_lease(l)], [lease_b])
        self.assertIn(aw.CLAIMED, self.t.labels("o/r", 7))

    def test_a_lease_past_its_expiry_is_cleared_and_the_ticket_is_free_again(self):
        dead = aw.lease_label("wsl-dead", T0 - dt.timedelta(minutes=1))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, dead])
        w = worker(self.t, self.clock)
        self.assertEqual(w.reap("o/r", 7, self.t.labels("o/r", 7)), [aw.LOCAL])
        self.assertIn(dead, self.t.deleted_labels, "a removed lease label is deleted from the repo")

    def test_a_live_lease_is_left_alone(self):
        live = aw.lease_label("wsl-b", T0 + dt.timedelta(minutes=10))
        self.t.add_labels("o/r", 7, [aw.CLAIMED, live])
        w = worker(self.t, self.clock)
        self.assertEqual(sorted(w.reap("o/r", 7, self.t.labels("o/r", 7))), sorted([aw.LOCAL, aw.CLAIMED, live]))

    def test_renewal_adds_the_new_lease_before_removing_the_old(self):
        w = worker(self.t, self.clock)
        old = w.claim("o/r", 7)
        self.clock.t = T0 + dt.timedelta(minutes=10)
        self.t.calls.clear()
        new = w.renew("o/r", 7, old)
        self.assertEqual([c[0] for c in self.t.calls], ["add", "remove"])
        self.assertEqual([l for l in self.t.labels("o/r", 7) if aw.parse_lease(l)], [new])


class ControllerTest(unittest.TestCase):
    """ADR-0081: each pass converges the actual state (records, processes) to the desired state (labels)."""

    def setUp(self):
        import tempfile
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.clock = Clock(T0)
        self.t = FakeTracker(self.clock)
        self.procs = FakeProcs()
        self.t.add_issue(7)
        self.w = self.new_worker()

    def new_worker(self, **over):
        return worker(self.t, self.clock, procs=self.procs, tmp=self.tmp, **over)

    def rec(self, n=7):
        return self.w.records.get("o/r", n)

    def leases(self, n=7):
        return [l for l in self.t.labels("o/r", n) if aw.parse_lease(l)]

    def push_and_open(self):
        self.t.branches.add("local/HM-07")
        self.t.open_pull("o/r", "local/HM-07", "main", "t", "b")

    def test_a_pass_admits_up_to_capacity_and_skips_claimed_finished_or_undeclared_tickets(self):
        for n in range(1, 6):
            self.t.add_issue(n)
        self.t.issues[2]["labels"].append(aw.DELIVERED)
        self.t.issues[3]["labels"].append(aw.HANDOFF)
        self.t.add_issue(9, body="no ticket header here")
        w = self.new_worker(max_parallel=2)
        self.assertEqual([n for _, n in w.tick()], [1, 4])
        self.assertEqual(sorted(r["number"] for r in w.records.all()), [1, 4])
        self.assertEqual(w.tick(), [], "at capacity, a later pass admits nothing")
        argv = self.procs.launched[0]
        self.assertEqual(argv[-2], "_session")
        rec = w.records.get("o/r", 1)
        self.assertEqual(argv[-1], str(w.records.path("o/r", 1)))
        self.assertIn("--agent=afs-migrator", rec["command"])
        self.assertEqual((rec["phase"], rec["branch"], rec["base"]), ("running", "local/HM-07", "main"))

    def test_the_sandbox_setting_decides_copilots_sandbox_and_how_services_are_reached(self):
        self.w.tick()
        self.assertNotIn("--sandbox", self.rec()["command"], "the default is none (ADR-0093)")
        self.assertEqual(self.rec()["reach"], "ports")
        self.t.add_issue(6)
        w = self.new_worker(sandbox="copilot")
        w.tick()
        self.assertIn("--sandbox", w.records.get("o/r", 6)["command"])
        self.assertEqual(w.records.get("o/r", 6)["reach"], "sockets", "Copilot's sandbox: socket files (ADR-0087)")
        self.t.add_issue(8)
        w = self.new_worker(sandbox="distro")
        w.tick()
        rec = w.records.get("o/r", 8)
        self.assertNotIn("--sandbox", rec["command"], "the dedicated distribution is the boundary (ADR-0088)")
        self.assertIn("--allow-all-tools", rec["command"])
        self.assertEqual(rec["reach"], "ports")

    def test_none_skips_the_isolation_checks_but_not_the_saved_copilot_sandbox(self):
        cfg = dict(aw.DEFAULTS, worker_id="w", targets=["o/r"], sandbox="none")
        present = {"copilot", "gh", "git", "uv"}
        which = lambda c: c if c in present else None
        args = dict(which=which, version=lambda c: (0, 11, 1), agents_dir=self.tmp / "none", auth=lambda: [])
        home = self.tmp / "copilot-home"
        home.mkdir()
        old = os.environ.get("COPILOT_HOME")
        os.environ["COPILOT_HOME"] = str(home)
        try:
            self.assertEqual(aw.preflight(cfg, **args), [], "no bwrap, no distro checks")
            (home / "settings.json").write_text('{"sandbox": {"enabled": true}}')
            self.assertIn("/sandbox disable", aw.preflight(cfg, **args)[0])
        finally:
            os.environ.pop("COPILOT_HOME", None)
            if old is not None:
                os.environ["COPILOT_HOME"] = old

    def test_an_earlier_sessions_closed_pr_on_the_branch_isnt_this_sessions(self):
        # a rerun of LI-01 reported "opened 2 PRs": the other was the first run's, closed before it
        launched = "2026-12-20T02:57:17+00:00"
        old = {"number": 224, "state": "closed", "created_at": "2026-12-20T01:28:00Z"}
        new = {"number": 227, "state": "open", "created_at": "2026-12-20T03:01:50Z"}
        self.assertEqual(aw.session_pulls([old, new], launched), [new])
        self.assertEqual(aw.session_pulls([new, dict(new, number=228)], launched), [new, dict(new, number=228)],
                         "two PRs from this session are still two")
        self.assertEqual(aw.session_pulls([old, new], None), [new], "an older record: open PRs only")
        self.w.tick()
        self.assertTrue(self.rec()["launched_at"].startswith("2026-12-18T21:00"))

    def test_a_session_that_pushes_and_opens_its_pr_is_delivered_and_forgotten(self):
        self.w.tick()
        ws = pathlib.Path(self.rec()["workspace"])
        ws.mkdir(parents=True, exist_ok=True)
        self.push_and_open()
        self.procs.end(self.rec())
        self.w.tick()
        labels = self.t.labels("o/r", 7)
        self.assertIn(aw.DELIVERED, labels)
        self.assertNotIn(aw.CLAIMED, labels)
        self.assertEqual(self.leases(), [])
        self.assertIsNone(self.rec())
        self.assertFalse(ws.exists(), "a delivered session's clone is removed: its work is on its branch")

    def test_a_setup_failure_is_reported_as_one_and_not_as_a_pushed_session(self):
        # WSL, adopt#83: the branch already existed, so "pushed", a 422 PR attempt and an old handoff were reported
        self.t.branches.add("local/HM-07")
        self.t.files.add(("local/HM-07", ".migration/handoffs/HM-07.md"))
        self.w.tick()
        self.procs.end(self.rec(), "setup failed: Command 'git checkout -b' returned non-zero exit status 128")
        self.w.tick()
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertNotIn("local/HM-07", self.t.pulls, "no PR is attempted for a session that never ran")
        note = next(c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7)
        self.assertIn("never started: setup failed", note)
        self.assertNotIn("pushed", note)
        self.assertNotIn("handoffs/HM-07.md", note)

    def test_a_role_this_machine_cant_run_is_reported_as_that_alone(self):
        # WSL, adopt#94: "the session pushed nothing (not run here: …)" when nothing was attempted
        self.w.tick()
        self.procs.end(self.rec(), "not run here: afs-migrator needs the test services; dispatch it to the cloud")
        self.w.tick()
        note = next(c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7)
        self.assertIn("- not run here: afs-migrator needs the test services", note)
        self.assertNotIn("pushed nothing", note)

    def continuation(self):
        self.t.issues[7]["body"] = BODY.replace("**Base branch:** `main`", "**Base branch:** `local/HM-07`")
        self.t.branches.add("local/HM-07")
        self.t.heads["local/HM-07"] = "aaa"
        self.t.pulls["local/HM-07"] = [{"number": 97, "state": "open", "base": {"ref": "main"},
                                         "created_at": "2026-12-01T00:00:00Z"}]
        self.w.tick()
        return self.rec()

    def test_a_continuation_works_on_the_open_pr_and_its_base(self):
        rec = self.continuation()
        self.assertEqual((rec["base"], rec["start_sha"], rec["pr_base"]), ("local/HM-07", "aaa", "main"))
        prompt = " ".join(rec["command"])
        self.assertIn("PR #97 is already open against `main`", prompt)
        self.t.heads["local/HM-07"] = "bbb"
        self.procs.end(rec)
        self.w.tick()
        self.assertIn(aw.DELIVERED, self.t.labels("o/r", 7))
        self.assertEqual(len(self.t.pulls["local/HM-07"]), 1, "the old PR is the session's; no new one")
        note = [c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7][-1]
        self.assertIn("PR #97", note)

    def test_a_continuation_that_pushes_nothing_or_keeps_the_old_handoff_is_judged_on_this_session(self):
        rec = self.continuation()
        self.t.files.add(("local/HM-07", ".migration/handoffs/HM-07.md"))
        self.procs.end(rec)
        self.w.tick()
        note = [c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7][-1]
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertIn("pushed nothing new", note)
        self.assertNotIn("wrote a handoff", note, "the earlier session's handoff isn't this one's")

    def test_a_continuation_that_writes_a_new_handoff_says_so(self):
        rec = self.continuation()
        self.t.heads["local/HM-07"] = "ccc"
        self.t.changes[("aaa", "ccc")] = [".migration/handoffs/HM-07.md"]
        self.procs.end(rec)
        self.w.tick()
        note = [c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7][-1]
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertIn("wrote a handoff", note)

    def test_a_pushed_branch_without_a_pr_gets_one_from_the_worker(self):
        self.w.tick()
        self.t.branches.add("local/HM-07")
        self.procs.end(self.rec())
        self.w.tick()
        self.assertIn(aw.DELIVERED, self.t.labels("o/r", 7))
        self.assertEqual(len(self.t.pulls["local/HM-07"]), 1)

    def test_a_handoff_file_or_a_failed_exit_is_a_handoff(self):
        self.w.tick()
        self.push_and_open()
        self.t.files.add(("local/HM-07", ".migration/handoffs/HM-07.md"))
        self.procs.end(self.rec())
        self.w.tick()
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        note = next(c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7)
        self.assertNotIn("no reason recorded", note, "synthetic LI-AUDIT2: the handoff explains it")
        self.assertIn("https://github.com/o/r/blob/local/HM-07/.migration/handoffs/HM-07.md", note)
        self.assertRegex(note, r"\(PR #\d+\)")
        self.t.add_issue(8)
        self.w.tick()
        self.procs.end(self.rec(8), "exit 2")
        self.w.tick()
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 8))

    def test_a_session_gone_without_a_result_is_lost_and_handed_off(self):
        self.w.tick()
        self.procs.end(self.rec(), outcome=None)          # killed, or the machine restarted
        self.w.tick()
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertIsNone(self.rec())

    def test_the_lease_is_renewed_each_third_and_the_record_follows(self):
        self.w.tick()
        first = self.rec()["lease"]
        self.clock.t = T0 + dt.timedelta(minutes=5)
        self.w.tick()
        self.assertEqual(self.rec()["lease"], first, "not due yet")
        self.clock.t = T0 + dt.timedelta(minutes=11)
        self.t.calls.clear()
        self.w.tick()
        self.assertNotEqual(self.rec()["lease"], first)
        self.assertEqual(self.leases(), [self.rec()["lease"]])
        self.assertEqual([c[0] for c in self.t.calls if c[0] in ("add", "remove")], ["add", "remove"])

    def test_a_session_past_its_deadline_is_stopped_and_handed_off(self):
        w = self.new_worker(session_minutes=20, lease_minutes=60)
        w.tick()
        pid = self.rec()["pid"]
        self.clock.t = T0 + dt.timedelta(minutes=21)
        w.tick()
        self.assertIn(pid, self.procs.stopped)
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertIsNone(self.rec())

    def test_an_unlimited_session_has_no_deadline_and_keeps_its_lease(self):
        w = self.new_worker(session_minutes="unlimited")
        w.tick()
        self.assertIsNone(self.rec()["deadline"])
        for hours in (3, 10, 48):
            self.clock.t = T0 + dt.timedelta(hours=hours)
            w.tick()
            self.assertEqual(self.rec()["phase"], "running")
            self.assertEqual(self.leases(), [self.rec()["lease"]], "the lease is renewed for as long as it runs")
        self.assertEqual(self.procs.stopped, [])
        self.push_and_open()
        self.procs.end(self.rec())
        w.tick()
        self.assertIn(aw.DELIVERED, self.t.labels("o/r", 7))

    def test_closing_the_issue_or_removing_the_local_label_cancels_the_session(self):
        self.w.tick()
        pid = self.rec()["pid"]
        self.t.issues[7]["state"] = "closed"
        self.w.tick()
        self.assertIn(pid, self.procs.stopped)
        self.assertIsNone(self.rec())
        self.assertEqual(self.leases(), [])
        self.assertNotIn(aw.HANDOFF, self.t.labels("o/r", 7), "a cancel isn't a handoff")
        self.t.add_issue(8)
        self.w.tick()
        pid = self.rec(8)["pid"]
        self.t.remove_label("o/r", 8, aw.LOCAL)
        self.w.tick()
        self.assertIn(pid, self.procs.stopped)
        self.assertIsNone(self.rec(8))

    def test_a_lease_removed_during_the_session_stops_it_and_hands_off(self):
        self.w.tick()
        pid = self.rec()["pid"]
        self.t.remove_label("o/r", 7, self.rec()["lease"])
        self.w.tick()
        self.assertIn(pid, self.procs.stopped)
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))

    def test_a_restarted_worker_adopts_running_sessions_without_relaunching(self):
        self.w.tick()
        launched = len(self.procs.launched)
        restarted = self.new_worker()                     # same records, the session still running
        self.clock.t = T0 + dt.timedelta(minutes=11)
        restarted.tick()
        self.assertEqual(len(self.procs.launched), launched)
        self.assertNotEqual(restarted.records.get("o/r", 7)["lease"], aw.lease_label("wsl-a", T0 + dt.timedelta(
            minutes=30)), "the adopted session's lease is renewed")
        self.push_and_open()
        self.procs.end(restarted.records.get("o/r", 7))
        restarted.tick()
        self.assertIn(aw.DELIVERED, self.t.labels("o/r", 7))

    def test_a_worker_that_died_after_launching_but_before_recording_adopts_the_session(self):
        self.w.tick()
        rec = self.rec()
        aw.write_json(pathlib.Path(rec["logs"]) / "started.json", {"pid": rec["pid"], "start": rec["start"]})
        rec.update(phase="claimed")
        rec.pop("pid")
        self.w.records.save(rec)
        launched = len(self.procs.launched)
        self.assertEqual(self.w.reconcile(rec), "running")
        self.assertEqual(len(self.procs.launched), launched)
        self.assertEqual(self.rec()["phase"], "running")

    def test_a_lease_of_ours_without_a_record_is_released_and_others_are_left_alone(self):
        mine = aw.lease_label("wsl-a", T0 + dt.timedelta(minutes=20))
        theirs = aw.lease_label("wsl-b", T0 + dt.timedelta(minutes=20))
        self.t.add_issue(8)
        self.t.add_labels("o/r", 7, [aw.CLAIMED, mine])
        self.t.add_labels("o/r", 8, [aw.CLAIMED, theirs])
        self.w.tick(admit=False)
        self.assertEqual(self.leases(7), [])
        self.assertNotIn(aw.CLAIMED, self.t.labels("o/r", 7))
        self.assertEqual(self.leases(8), [theirs])

    def test_draining_admits_nothing_and_run_stops_once_idle(self):
        self.w.tick()
        (self.w.records.root / "draining").touch()
        self.t.add_issue(8)
        self.assertEqual(self.w.tick(), [])
        self.push_and_open()
        self.procs.end(self.rec())
        self.assertEqual(self.w.run(), 0)
        self.assertFalse((self.w.records.root / "draining").exists())
        self.assertIsNone(self.rec(8))

    def test_once_admits_then_reconciles_until_its_sessions_end(self):
        def sleep(_):
            for r in w.records.all():
                self.procs.end(r, "exit 1")
        w = worker(self.t, self.clock, procs=self.procs, tmp=self.tmp)
        w.sleep = sleep
        self.assertEqual(w.once(), [("o/r", 7)])
        self.assertEqual(w.records.all(), [])
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))

    def test_a_cancelled_runner_job_hands_its_session_off(self):
        """DR-10: the runner's cancel killed everything; #286 stayed claimed with a live lease and no cost record."""
        import signal as _signal
        self.t.issues[7]["labels"] = ["afs:ticket", "afs:worker:self-hosted"]
        w = worker(self.t, self.clock, procs=self.procs, tmp=self.tmp, label="afs:worker:self-hosted", only_issue=7)
        before = _signal.getsignal(_signal.SIGINT)

        def sleep(_):
            raise aw.Cancelled("SIGINT")
        w.sleep = sleep
        with self.assertRaises(SystemExit) as e:
            w.once()
        self.assertEqual(e.exception.code, 130)
        labels = self.t.labels("o/r", 7)
        self.assertIn(aw.HANDOFF, labels)
        self.assertNotIn(aw.CLAIMED, labels)
        self.assertEqual([l for l in labels if aw.parse_lease(l)], [])
        self.assertEqual(w.records.all(), [])
        self.assertTrue(self.procs.stopped, "the session was stopped, so its cost gets recorded")
        self.assertTrue(any(c[0] == "comment" and "the runner's job was cancelled (SIGINT)" in c[2] for c in self.t.calls))
        self.assertIs(_signal.getsignal(_signal.SIGINT), before, "the handlers are put back")

    def test_the_cancel_handler_names_the_signal_and_passes_the_broad_excepts(self):
        import signal as _signal
        with self.assertRaises(aw.Cancelled) as e:
            aw._cancelled(_signal.SIGTERM, None)
        self.assertEqual(str(e.exception), "SIGTERM")
        self.assertFalse(issubclass(aw.Cancelled, Exception))

    def test_a_local_once_keeps_the_default_signal_handling(self):
        import signal as _signal
        before = _signal.getsignal(_signal.SIGINT)
        seen = []
        def sleep(_):
            seen.append(_signal.getsignal(_signal.SIGINT))
            for r in self.w.records.all():
                self.procs.end(r, "exit 1")
        self.w.sleep = sleep
        self.w.once()
        self.assertTrue(seen)
        self.assertTrue(all(h is before for h in seen))

    def test_the_runner_job_execs_the_worker_and_hands_off_after_a_cancel(self):
        text = (pathlib.Path(__file__).resolve().parents[1] / "templates/target/afs-self-hosted.yml").read_text()
        work = text.split("- name: Work the ticket", 1)[1].split("- name:", 1)[0]
        self.assertIn("exec python .migration/harness/tools/afs-worker once", work)
        backstop = text.split("- name: Hand off a cancelled session", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: cancelled()", backstop)
        self.assertIn("afs-worker abort --config", backstop)
        self.assertLess(text.index("Hand off a cancelled session"), text.index("- name: Session log"))

    def test_abort_stops_every_session_and_hands_it_off(self):
        self.w.tick()
        pid = self.rec()["pid"]
        self.w.abort()
        self.assertIn(pid, self.procs.stopped)
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertEqual(self.w.records.all(), [])

    def test_logs_finds_a_sessions_log_by_the_names_stop_takes(self):
        # the operator's request (afs-debug#1): follow an active session's log, not only the loop's
        self.w.tick()
        log = str(pathlib.Path(self.rec()["logs"]) / "session.log")
        for name in ("HM-07", "o/r#7", "#7", "7"):
            self.assertEqual(aw.session_log(self.w.cfg, name), log)
        self.assertEqual(aw.active_logs(self.w.cfg), [f"HM-07 (o/r#7): {log}"])
        self.w.abort("HM-07")
        older = pathlib.Path(self.w.cfg["work_root"]) / "logs/HM-07-20261201T000000"
        older.mkdir(parents=True)
        (older / "session.log").write_text("")
        self.assertEqual(aw.session_log(self.w.cfg, "HM-07"), log, "a finished ticket: its newest session folder")
        self.assertEqual(aw.active_logs(self.w.cfg), [])
        with self.assertRaisesRegex(ValueError, "no session matches 'HM-99'"):
            aw.session_log(self.w.cfg, "HM-99")

    def test_two_sessions_claimed_in_the_same_minute_keep_their_leases_when_one_ends(self):
        # the lifecycle drill (afs-debug#1): DR-01 and DR-02 shared afs:lease:drill-wsl:<minute>; stopping DR-01
        # deleted the repository label, GitHub took it off DR-02 too, and DR-02 was stopped as lease-less
        self.t.add_issue(8)
        self.w.tick()
        a, b = self.rec(7), self.rec(8)
        self.assertEqual(a["lease"], b["lease"], "the same worker and expiry minute: one label name")
        self.w.abort("o/r#7")
        self.w.tick()
        self.assertIn(b["lease"], self.t.labels("o/r", 8), "the other session keeps its lease")
        self.assertIsNotNone(self.rec(8), "and keeps running")
        self.assertNotIn(b["lease"], self.t.deleted_labels, "a lease still in use is never deleted")
        self.clock.t += dt.timedelta(minutes=12)          # past 1/3 of the 30-minute lease: #8 renews
        self.w.tick()
        self.assertNotEqual(self.rec(8)["lease"], b["lease"])
        self.assertIn(self.rec(8)["lease"], self.t.labels("o/r", 8))

    def test_renewal_and_adoption_are_logged(self):
        lines = []
        w = self.new_worker(log=lines.append)
        w.tick()
        self.clock.t += dt.timedelta(minutes=12)
        w.tick()
        self.assertTrue(any("lease renewed to" in l for l in lines), lines)
        again = []
        restarted = self.new_worker(log=again.append)      # a new loop finds the session running
        restarted.tick()
        self.assertTrue(any("adopted: session pid" in l for l in again), again)
        restarted.tick()
        self.assertEqual(sum("adopted" in l for l in again), 1, "said once per loop")

    def test_clean_removes_old_clones_no_session_holds(self):
        import os as _os
        root = pathlib.Path(self.w.cfg["work_root"])
        self.w.tick()
        held = pathlib.Path(self.rec()["workspace"])
        held.mkdir(parents=True, exist_ok=True)
        old = root / "o__r" / "HM-01-20261201T000000"
        new = root / "o__r" / "HM-02-20261219T000000"
        logs = root / "logs" / "HM-01-20261201T000000"
        for d in (old, new, logs):
            d.mkdir(parents=True, exist_ok=True)
        past = 1_700_000_000
        for d in (old, held, logs):
            _os.utime(d, (past, past))
        gone, _ = aw.clean(self.w.cfg, 7, records=self.w.records, now_ts=past + 30 * 86400)
        self.assertEqual(gone, [str(old)], "the held clone, a recent one and the logs stay")
        self.assertTrue(new.exists() and held.exists() and logs.exists())

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores folder permissions; CI runs as a user")
    def test_a_read_only_source_copy_is_removed_with_its_clone(self):
        """LI-04 on 0.3.5: the log said the clone was removed; `.source` (read-only, ADR-0090) was still there."""
        import os as _os
        import stat as _stat
        ws = self.tmp / "o__r" / "LI-04-20261220T144525"
        deep = ws / ".source" / "src" / "main"
        deep.mkdir(parents=True)
        (deep / "App.java").write_text("class App {}")
        for d in (deep, deep.parent, deep.parent.parent):
            _os.chmod(d, _stat.S_IRUSR | _stat.S_IXUSR)
        self.assertTrue(aw.remove_tree(ws))
        self.assertFalse(ws.exists())

    def test_clean_reports_only_what_it_removed(self):
        import os as _os
        root = pathlib.Path(self.w.cfg["work_root"])
        old = root / "o__r" / "HM-01-20261201T000000"
        old.mkdir(parents=True)
        _os.utime(old, (1_700_000_000, 1_700_000_000))
        real = aw.remove_tree
        aw.remove_tree = lambda p: False
        try:
            self.assertEqual(aw.clean(self.w.cfg, 7, records=self.w.records, now_ts=1_700_000_000 + 30 * 86400)[0], [])
        finally:
            aw.remove_tree = real

    def test_clean_keeps_a_clone_with_unpushed_commits_unless_forced(self):
        """WSL, 2026-12-20: clean deleted LI-AUDIT2's clone, whose verified archive was only in a local commit."""
        import os as _os
        import subprocess as _sp
        root = pathlib.Path(self.w.cfg["work_root"])
        remote = self.tmp / "remote.git"
        _sp.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        ws = root / "o__r" / "LI-AUDIT2-20261220T172732"
        _sp.run(["git", "clone", "-q", str(remote), str(ws)], check=True, capture_output=True)
        g = lambda *a: _sp.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                               capture_output=True)
        g("commit", "-q", "--allow-empty", "-m", "base")
        g("push", "-q", "origin", "HEAD")
        g("commit", "-q", "--allow-empty", "-m", "verified archive")
        _os.utime(ws, (1_700_000_000, 1_700_000_000))
        later = 1_700_000_000 + 30 * 86400
        gone, kept = aw.clean(self.w.cfg, 7, records=self.w.records, now_ts=later)
        self.assertEqual(gone, [])
        self.assertEqual([c.split(" ", 1)[1] for c in kept[str(ws)]], ["verified archive"])
        self.assertTrue(ws.exists())
        gone, kept = aw.clean(self.w.cfg, 7, records=self.w.records, now_ts=later, force=True)
        self.assertEqual((gone, kept), ([str(ws)], {}))
        self.assertFalse(ws.exists())

    def clone_with_remote(self, name):
        import subprocess as _sp
        root = pathlib.Path(self.w.cfg["work_root"])
        remote = self.tmp / f"{name}.git"
        _sp.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        ws = root / "o__r" / name
        _sp.run(["git", "clone", "-q", str(remote), str(ws)], check=True, capture_output=True)
        g = lambda *a: _sp.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                               capture_output=True)
        g("commit", "-q", "--allow-empty", "-m", "base")
        g("push", "-q", "origin", "HEAD:main")
        return ws, remote, g

    def clean_later(self, ws, force=False):
        import os as _os
        _os.utime(ws, (1_700_000_000, 1_700_000_000))
        return aw.clean(self.w.cfg, 7, records=self.w.records, now_ts=1_700_000_000 + 30 * 86400, force=force)

    def test_clean_keeps_commits_whose_remote_branch_was_deleted(self):
        """WSL: a pushed branch deleted on GitHub left a stale origin/ ref, so clean counted the commits as pushed."""
        import subprocess as _sp
        ws, remote, g = self.clone_with_remote("LI-X-1")
        g("checkout", "-q", "-b", "local/LI-X")
        g("commit", "-q", "--allow-empty", "-m", "work")
        g("push", "-q", "origin", "local/LI-X")
        _sp.run(["git", "--git-dir", str(remote), "branch", "-D", "local/LI-X"], check=True, capture_output=True)
        gone, kept = self.clean_later(ws)
        self.assertEqual(gone, [])
        self.assertTrue(any("work" in c for c in kept[str(ws)]))

    def test_clean_keeps_uncommitted_files_but_not_the_hooks_records(self):
        ws, _, _ = self.clone_with_remote("LI-X-2")
        (ws / ".migration/costs").mkdir(parents=True)
        (ws / ".migration/costs/s1.json").write_text("{}")
        gone, kept = self.clean_later(ws)
        self.assertEqual((gone, kept), ([str(ws)], {}), "only the hooks' records: nothing to keep")
        ws, _, _ = self.clone_with_remote("LI-X-3")
        (ws / "notes.md").write_text("only copy")
        gone, kept = self.clean_later(ws)
        self.assertEqual(gone, [])
        self.assertIn("1 uncommitted file(s), e.g. notes.md", kept[str(ws)])

    def test_a_self_hosted_job_works_only_its_issue_with_its_label(self):
        """ADR-0099: the runner's job claims the one issue it was started for, by the self-hosted label."""
        self.t.add_issue(8, body=BODY.replace("HM-07", "HM-08"))
        self.t.add_issue(9, body=BODY.replace("HM-07", "HM-09"))
        for n in (8, 9):
            self.t.issues[n]["labels"] = ["afs:ticket", "afs:worker:self-hosted"]
        w = self.new_worker(label="afs:worker:self-hosted", only_issue=9)
        w.tick()
        self.assertIsNotNone(w.records.get("o/r", 9))
        self.assertIsNone(w.records.get("o/r", 8), "not the job's issue")
        self.assertIsNone(w.records.get("o/r", 7), "a local ticket isn't the runner's")

    def test_a_self_hosted_job_reads_its_issue_not_the_label_listing(self):
        """DR-09 retest: the listing by label lagged the label the manual start had just added."""
        self.t.add_issue(9, body=BODY.replace("HM-07", "HM-09"))
        self.t.issues[9]["labels"] = ["afs:ticket", "afs:worker:self-hosted"]
        w = self.new_worker(label="afs:worker:self-hosted", only_issue=9)
        w.t.candidates = lambda *a, **k: []                  # the listing hasn't caught up
        self.assertEqual(w.tick(), [("o/r", 9)])
        self.t.issues[9]["labels"] = ["afs:ticket", "afs:worker:self-hosted", aw.DELIVERED]
        w2 = self.new_worker(label="afs:worker:self-hosted", only_issue=9)
        self.assertEqual(w2.tick(), [])

    def test_a_self_hosted_job_says_why_it_worked_nothing(self):
        """DR-09: a run started by hand for an issue without the label found no candidate and ended green."""
        self.t.add_issue(9, body=BODY.replace("HM-07", "HM-09"))
        w = self.new_worker(label="afs:worker:self-hosted", only_issue=9)
        self.assertEqual(w.tick(), [])
        self.assertIn("doesn't have the label `afs:worker:self-hosted`", w.why_not("o/r", 9))
        self.t.issues[9]["labels"] = ["afs:ticket", "afs:worker:self-hosted", aw.DELIVERED]
        self.assertIn("already delivered", w.why_not("o/r", 9))
        self.t.issues[9]["state"] = "closed"
        self.assertEqual(w.why_not("o/r", 9), "it is closed")

    def test_a_self_hosted_workflow_labels_a_ticket_started_by_hand(self):
        text = (pathlib.Path(__file__).resolve().parents[1] / "templates/target/afs-self-hosted.yml").read_text()
        step = text.split("- name: Label the ticket", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: github.event_name == 'workflow_dispatch'", step)
        self.assertIn("GH_TOKEN: ${{{{ github.token }}}}", step, "its events start no second job")
        self.assertIn("labels[]=afs:worker:self-hosted", step)
        self.assertLess(text.index("- name: Label the ticket"), text.index("- name: Work the ticket"))

    def test_operator_commands_also_write_the_loop_log(self):
        log = self.tmp / "worker.log"
        aw.loop_log(str(log))("o/r#7: stopped by the operator")
        self.assertRegex(log.read_text(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ o/r#7: stopped by the operator\n$")

    def test_expired_lease_labels_are_swept_from_the_repository(self):
        self.t.extra_labels = ["afs:lease:wsl-old:20261218T2000Z", "afs:lease:wsl-a:20991231T2359Z", "afs:claimed"]
        self.w.tick()
        self.assertIn("afs:lease:wsl-old:20261218T2000Z", self.t.deleted_labels, "expired: no live session holds it")
        self.assertNotIn("afs:lease:wsl-a:20991231T2359Z", self.t.deleted_labels)
        self.assertNotIn("afs:claimed", self.t.deleted_labels)

    def test_a_delivery_says_so_on_the_issue_with_its_pr(self):
        """WSL, LI-ACCEPT2: a delivery added no comment, so an earlier run's handoff note stayed the newest."""
        self.w.tick()
        self.push_and_open()
        self.procs.end(self.rec())
        self.w.tick()
        self.assertIn(aw.DELIVERED, self.t.labels("o/r", 7))
        note = next(c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7)
        self.assertIn("delivered this ticket", note)
        self.assertRegex(note, r"PR #\d+")

    def test_a_pr_the_worker_cant_open_is_a_handoff_not_a_retry_loop(self):
        """DR-05 on the self-hosted runner: POST /pulls failed every pass for 18 minutes until the job was
        cancelled, with the lease lapsing and no handoff."""
        def refuse(*a, **k):
            raise RuntimeError("gh api POST repos/o/r/pulls: GitHub Actions is not permitted to create or approve "
                               "pull requests")
        self.t.open_pull = refuse
        self.w.tick()
        self.t.branches.add("local/HM-07")
        self.procs.end(self.rec())
        self.w.tick()
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 7))
        self.assertIsNone(self.rec(), "the session is finished, not retried")
        note = next(c[2] for c in self.t.calls if c[0] == "comment" and c[1] == 7)
        self.assertIn("couldn't open its PR: gh api POST repos/o/r/pulls: GitHub Actions is not permitted", note)

    def test_a_handoff_says_why_on_the_issue(self):
        self.w.tick()
        self.w.abort("o/r#7")
        self.w.tick()
        comments = [c for c in self.t.calls if c[0] == "comment" and c[1] == 7]
        self.assertEqual(len(comments), 1)
        self.assertIn("handed this ticket off", comments[0][2])
        self.assertIn("stopped by the operator", comments[0][2])

    def test_stopping_one_session_hands_it_off_and_leaves_the_others_running(self):
        self.t.add_issue(8, body=BODY.replace("HM-07", "HM-08"))
        self.t.add_issue(9, body=BODY.replace("HM-07", "HM-09"))
        self.w.tick()
        pids = {n: self.rec(n)["pid"] for n in (7, 8, 9)}
        self.assertEqual([r["ticket"] for r in self.w.abort("HM-08")], ["HM-08"])
        self.assertEqual(self.procs.stopped, [pids[8]])
        self.assertIn(aw.HANDOFF, self.t.labels("o/r", 8))
        self.assertEqual(self.leases(8), [])
        self.assertIsNone(self.rec(8))
        for n in (7, 9):
            self.assertEqual(self.rec(n)["phase"], "running")
            self.assertNotIn(aw.HANDOFF, self.t.labels("o/r", n))
        self.w.tick()
        self.assertEqual(self.procs.stopped, [pids[8]], "the loop carries on with the others")
        # other ways to name a session, and names that don't pick exactly one
        self.assertEqual([r["number"] for r in self.w.abort("o/r#9")], [9])
        self.assertEqual([r["number"] for r in self.w.abort("#7")], [7])
        with self.assertRaises(ValueError) as e:
            self.w.abort("HM-99")
        self.assertIn("no session matches", str(e.exception))

    def test_a_record_an_operator_ended_mid_pass_is_skipped(self):
        self.w.tick()
        listed = self.rec()
        self.w.abort("HM-07")
        with self.w.records.locked(listed) as now_:
            self.assertIsNone(now_)
        self.w.tick()                                     # nothing to reconcile, nothing relaunched
        self.assertEqual(len(self.procs.launched), 1)

    def test_one_record_failing_to_reconcile_never_stops_the_others(self):
        self.t.add_issue(8)
        self.w.tick()
        broken = self.t.issue

        def issue(repo, n):
            if n == 7:
                raise RuntimeError("API down")
            return broken(repo, n)
        self.t.issue = issue
        self.procs.end(self.rec(8), "exit 1")
        self.w.tick()
        self.assertIsNotNone(self.rec(7), "kept for the next pass")
        self.assertIsNone(self.rec(8))


SETUP_STUB = """import pathlib, sys
a = sys.argv[1:]
root = pathlib.Path(a[a.index("--root") + 1])
with open(root.parent / "setup-calls.txt", "a") as f:
    f.write(" ".join([a[0], a[a.index("--isolate") + 1], a[a.index("--home") + 1]]) + "\\n")
if a[0] == "all":
    open(a[a.index("--env-file") + 1], "a").write("AFS_SETUP=ran\\n")
    open(a[a.index("--path-file") + 1], "a").write("/opt/afs-session-bin\\n")
sys.exit(EXIT)
"""


@unittest.skipUnless(pathlib.Path("/proc/self/stat").exists() and shutil.which("git"), "needs Linux /proc and git")
class RealProcessTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = pathlib.Path(tempfile.mkdtemp())

    def test_stop_ends_the_whole_process_group_and_a_reused_pid_is_not_the_session(self):
        procs = aw.Procs()
        pid, start = procs.launch(["sh", "-c", "sleep 60 & sleep 60; wait"], cwd=str(self.tmp),
                                  log=str(self.tmp / "log"))
        self.assertTrue(procs.alive(pid, start))
        self.assertFalse(procs.alive(pid, "not-its-start-time"))
        procs.stop(pid, start, grace=2)
        self.assertFalse(procs.alive(pid, start))
        r = subprocess.run(["pgrep", "-g", str(pid)], capture_output=True)
        self.assertNotEqual(r.returncode, 0, "nothing is left in the session's process group")

    def origin(self, agents=("afs-migrator",), setup_exit=0, setup=True):
        src = self.tmp / "src"
        (src / ".github/agents").mkdir(parents=True)
        for a in agents:
            (src / f".github/agents/{a}.agent.md").write_text("x")
        if setup:   # a stand-in afs-session-setup: logs its calls next to the clone, exports one value and one dir
            tool = src / aw.SETUP_TOOL
            tool.parent.mkdir(parents=True)
            tool.write_text(SETUP_STUB.replace("EXIT", str(setup_exit)))
        g = ["git", "-C", str(src), "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "init"], check=True)
        return src

    def session_record(self, src, command, role="afs-migrator"):
        ws, logs = self.tmp / "ws", self.tmp / "logs"
        logs.mkdir()
        rec = {"repo": "o/r", "number": 7, "ticket": "HM-07", "role": role, "base": "main", "branch": "local/HM-07",
               "workspace": str(ws), "logs": str(logs), "clone": ["git", "clone", "-q", str(src), str(ws)],
               "command": command}
        path = self.tmp / "rec.json"
        path.write_text(json.dumps(rec))
        return path, ws, logs

    def test_copilots_exit_summary_goes_into_the_sessions_cost_record(self):
        # the operator's point: Copilot prints credits and tokens as it exits (ADR-0082)
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c",
            "mkdir -p .migration/costs && echo '{\"session_id\": \"s1\"}' > .migration/costs/s1.json && "
            f"printf 'AI Credits 15.37 (4m 16s)\\nTokens     \\342\\206\\221 1.7m (1.6m cached, 72.3k written) "
            f"\\342\\200\\242 \\342\\206\\223 9.9k (1.9k reasoning)\\n' >> {self.tmp / 'logs/session.log'}"])
        aw.run_session(path)
        record = json.loads((ws / ".migration/costs/s1.json").read_text())
        self.assertEqual(record["session_id"], "s1")
        self.assertEqual(record["copilot_summary"]["ai_credits"], 15.37)
        self.assertEqual(record["copilot_summary"]["tokens"],
                         {"input": 1700000, "cached": 1600000, "written": 72300, "output": 9900, "reasoning": 1900})
        self.assertFalse(record["copilot_summary"]["verified"])

    def test_the_session_process_clones_branches_runs_the_agent_and_records_its_result(self):
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c", "git branch --show-current > ran.txt"])
        self.assertEqual(aw.run_session(path), 0)
        self.assertEqual((ws / "ran.txt").read_text().strip(), "local/HM-07")
        self.assertEqual(aw.read_json(logs / "result.json"), {"outcome": "ok", "finish": "no session record to commit"})
        self.assertIn("pid", aw.read_json(logs / "started.json"))

    def test_the_session_commits_its_own_cost_record_after_the_agent_pushed(self):
        src = self.origin()
        bare = self.tmp / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)], check=True)
        agent = ("git -c user.email=a@a -c user.name=agent commit -q --allow-empty -m work && "
                 "git push -q origin HEAD:refs/heads/local/HM-07 && "     # the agent pushes its work...
                 "mkdir -p .migration/costs && echo '{\"session_id\": \"s1\"}' > .migration/costs/s1.json && "
                 "mkdir -p .migration/evidence/finish-check && echo '{}' > .migration/evidence/finish-check/s1.json && "
                 "echo scratch > notes.txt")                              # ...then the hooks write their records
        path, ws, logs = self.session_record(bare, ["sh", "-c", agent])
        aw.run_session(path)
        result = aw.read_json(logs / "result.json")
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(result["finish"], "committed .migration/costs/s1.json, "
                                           ".migration/evidence/finish-check/s1.json to local/HM-07")
        files = subprocess.run(["git", "--git-dir", str(bare), "show", "--name-only", "--format=%s", "local/HM-07"],
                               capture_output=True, text=True).stdout.split()
        self.assertIn(".migration/costs/s1.json", files)
        self.assertIn(".migration/evidence/finish-check/s1.json", files, "the finish-check record too (adopt#83)")
        self.assertNotIn("notes.txt", files, "only session records are committed")

    def test_without_a_pushed_branch_the_record_stays_uncommitted(self):
        agent = "mkdir -p .migration/costs && echo '{}' > .migration/costs/s1.json"
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c", agent])
        aw.run_session(path)
        self.assertEqual(aw.read_json(logs / "result.json")["finish"],
                         "local/HM-07 isn't pushed; the session record stays uncommitted")

    def test_a_role_the_target_lacks_never_runs_the_agent(self):
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c", "touch ran.txt"], role="afs-verifier")
        aw.run_session(path)
        self.assertFalse((ws / "ran.txt").exists())
        self.assertIn("no .github/agents/afs-verifier.agent.md", aw.read_json(logs / "result.json")["outcome"])

    def test_setup_prepares_the_clone_before_the_agent_and_the_agent_gets_its_environment(self):
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c", 'echo "$AFS_SETUP $PATH" > env.txt'])
        aw.run_session(path)
        value, agent_path = (ws / "env.txt").read_text().split()
        self.assertEqual(value, "ran")
        self.assertTrue(agent_path.startswith("/opt/afs-session-bin:"), "setup's PATH entries come first")
        calls = (self.tmp / "setup-calls.txt").read_text().splitlines()
        self.assertEqual([c.split()[0] for c in calls], ["all", "down"], "services come down after the agent")
        self.assertEqual(calls[0].split()[1:], ["logs", str(ws / ".afs-local")],
                         "the services are the session's own project; tools go in the clone")

    def test_a_failed_setup_never_runs_the_agent_and_still_takes_the_services_down(self):
        path, ws, logs = self.session_record(self.origin(setup_exit=1), ["sh", "-c", "touch ran.txt"])
        aw.run_session(path)
        self.assertFalse((ws / "ran.txt").exists())
        self.assertIn("session setup failed", aw.read_json(logs / "result.json")["outcome"])
        self.assertEqual([c.split()[0] for c in (self.tmp / "setup-calls.txt").read_text().splitlines()],
                         ["all", "down"])

    def test_a_target_without_the_setup_script_never_runs_the_agent(self):
        path, ws, logs = self.session_record(self.origin(setup=False), ["sh", "-c", "touch ran.txt"])
        aw.run_session(path)
        self.assertFalse((ws / "ran.txt").exists())
        self.assertIn("afs-session-setup", aw.read_json(logs / "result.json")["outcome"])

    def test_a_stopped_session_still_takes_its_services_down(self):
        path, ws, logs = self.session_record(self.origin(), ["sh", "-c", "touch started.txt; sleep 30"])
        p = subprocess.Popen([sys.executable, str(ROOT / "tools/afs-worker"), "_session", str(path)],
                             start_new_session=True)
        import time as _time
        for _ in range(200):
            if (ws / "started.txt").exists():
                break
            _time.sleep(0.05)
        os.killpg(p.pid, signal.SIGTERM)          # what Procs.stop sends: the whole group
        p.wait(timeout=20)
        self.assertEqual([c.split()[0] for c in (self.tmp / "setup-calls.txt").read_text().splitlines()],
                         ["all", "down"])

    def test_distro_mode_refuses_a_distro_that_reaches_windows(self):
        proc = self.tmp / "proc"
        (proc / "sys/fs/binfmt_misc").mkdir(parents=True)
        (proc / "version").write_text("Linux version 6.6.87.2-microsoft-standard-WSL2")
        (proc / "mounts").write_text("C:\\ /mnt/c 9p rw,relatime 0 0\nnone /usr/lib/wsl/drivers 9p ro 0 0\n")
        (proc / "sys/fs/binfmt_misc/WSLInterop").write_text("enabled\ninterpreter /init\n")
        none = self.tmp / "no-settings.json"
        problems = aw.distro_problems(proc, none)
        self.assertEqual(len(problems), 2)
        self.assertIn("/mnt/c", problems[0])
        self.assertIn("interop", problems[1])
        (proc / "mounts").write_text("none /usr/lib/wsl/drivers 9p ro 0 0\n")
        (proc / "sys/fs/binfmt_misc/WSLInterop").write_text("disabled\n")
        self.assertEqual(aw.distro_problems(proc, none), [], "locked down: a boundary")
        saved = self.tmp / "settings.json"
        saved.write_text('{"sandbox": {"enabled": true}}')
        self.assertIn("/sandbox disable", aw.distro_problems(proc, saved)[0],
                      "a saved sandbox setting would sandbox the session anyway")
        saved.write_text('{"sandbox": {"enabled": false}}')
        self.assertEqual(aw.distro_problems(proc, saved), [])
        (proc / "version").write_text("Linux version 6.8.0-generic")
        (proc / "mounts").write_text("C:\\ /mnt/c 9p rw 0 0\n")
        self.assertEqual(aw.distro_problems(proc, none), [], "not WSL: a dedicated machine, nothing more to check")

    def test_distro_mode_runs_copilot_without_its_sandbox_and_reaches_services_by_port(self):
        tool = self.tmp / "ws" / aw.SETUP_TOOL
        tool.parent.mkdir(parents=True)
        tool.write_text("")
        (self.tmp / "logs").mkdir()
        setup = aw.session_setup(self.tmp / "ws", self.tmp / "logs", "ports")
        self.assertEqual(setup["command"][setup["command"].index("--reach") + 1], "ports")
        self.assertNotIn("--reach", aw.session_setup(self.tmp / "ws", self.tmp / "logs")["command"],
                         "older target harness copies don't know --reach")

    def test_copilot_summary_parsing(self):
        self.assertIsNone(aw.copilot_summary("nothing here"))
        got = aw.copilot_summary("AI Credits 3 (12s)\nlater\nAI Credits 1,204.5\n")
        self.assertEqual((got["ai_credits"], "duration" in got, "tokens" in got), (1204.5, False, False),
                         "the last summary; parts it lacks are left out")
        got = aw.copilot_summary("Tokens \u2191 812 \u2022 \u2193 40")
        self.assertEqual(got["tokens"], {"input": 812, "output": 40})
        self.assertEqual(aw.amount("1.25b"), 1250000000)

    def test_session_env_applies_exports_and_puts_the_newest_path_entry_first(self):
        env, path = self.tmp / "e", self.tmp / "p"
        env.write_text("A=1\nB=x=y\nA=2\n")
        path.write_text("/rtk/bin\n/venv/bin\n")
        got = aw.session_env({"PATH": "/usr/bin", "C": "3"}, env, path)
        self.assertEqual((got["A"], got["B"], got["C"]), ("2", "x=y", "3"))
        self.assertEqual(got["PATH"], "/venv/bin:/rtk/bin:/usr/bin")

    def test_the_controller_runs_a_real_session_end_to_end(self):
        src = self.origin()
        clock = Clock(T0)
        t = FakeTracker(clock)
        t.add_issue(7)
        t.clone_command = lambda repo, ws: ["git", "clone", "-q", str(src), str(ws)]
        w = worker(t, clock, procs=aw.Procs(), tmp=self.tmp,
                   agent_command=["sh", "-c", "echo {agent} > agent.txt"])
        w.self_cmd = [sys.executable, str(ROOT / "tools/afs-worker")]
        w.tick()
        rec = w.records.get("o/r", 7)
        import time as _time
        for _ in range(100):
            if not w.procs.alive(rec["pid"], rec["start"]):
                break
            _time.sleep(0.1)
        self.assertEqual(aw.read_json(pathlib.Path(rec["logs"]) / "result.json")["outcome"], "ok")
        self.assertEqual((pathlib.Path(rec["workspace"]) / "agent.txt").read_text().strip(), "afs-migrator")
        t.branches.add("local/HM-07")
        t.open_pull("o/r", "local/HM-07", "main", "t", "b")
        w.tick()
        self.assertIn(aw.DELIVERED, t.labels("o/r", 7))
        self.assertEqual(w.records.all(), [])


class GitHubTrackerTest(unittest.TestCase):
    def test_a_session_clones_with_plain_git_not_graphql(self):
        # `gh repo clone` resolves the repository through GraphQL, which some environments refuse (live drill).
        self.assertEqual(aw.GitHub().clone_command("o/r", "/w/x"),
                         ["git", "clone", "--quiet", "https://github.com/o/r.git", "/w/x"])


class AuthTest(unittest.TestCase):
    """Installing needs no sign-in; check names each one working needs."""

    def runner(self, gh_ok=True, cred_out="protocol=https\nhost=github.com\nusername=x\npassword=t\n"):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw.get("env", {}).get("GIT_TERMINAL_PROMPT")))
            ok = gh_ok if cmd[0] == "gh" else bool(cred_out)
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, stdout=cred_out if cmd[0] == "git" else "", stderr="")
        return run, calls

    def test_signed_in_everywhere_is_fine_and_git_is_never_allowed_to_prompt(self):
        run, calls = self.runner()
        self.assertEqual(aw.auth_problems(run=run, env={}, which=lambda c: c), [])
        self.assertEqual(calls[1], (["git", "credential", "fill"], "0"))

    def test_each_missing_sign_in_is_named_with_its_command(self):
        run, _ = self.runner(gh_ok=False, cred_out="")
        problems = aw.auth_problems(run=run, env={}, which=lambda c: c)
        self.assertEqual(len(problems), 2)
        self.assertIn("run gh auth login", problems[0])
        self.assertIn("run gh auth setup-git", problems[1])

    def test_a_classic_pat_that_copilot_would_use_first_is_a_problem(self):
        run, _ = self.runner()
        bad = aw.auth_problems(run=run, env={"GH_TOKEN": "ghp_abc"}, which=lambda c: c)
        self.assertTrue(any("GH_TOKEN holds a classic PAT" in p for p in bad))
        # Copilot CLI reads COPILOT_GITHUB_TOKEN first: a fine-grained token there wins over a classic one later
        self.assertEqual(aw.auth_problems(run=run, env={"COPILOT_GITHUB_TOKEN": "github_pat_x", "GITHUB_TOKEN": "ghp_y"},
                                          which=lambda c: c), [])

    def test_preflight_reports_sign_ins_once_the_tools_are_there(self):
        cfg = config()
        which = lambda c: c
        problems = aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1), agents_dir=pathlib.Path("/nonexistent"),
                                auth=lambda: ["gh isn't signed in to github.com: run gh auth login"])
        self.assertEqual(problems, ["gh isn't signed in to github.com: run gh auth login"])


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
        self.assertEqual(aw.preflight(config(), which=which, version=lambda c: (0, 11, 1), agents_dir=agents, auth=lambda: []), [])
        (agents / "afs-migrator.agent.md").write_text("x")
        problems = aw.preflight(config(), which=which, version=lambda c: (0, 11, 1), agents_dir=agents, auth=lambda: [])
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
        cfg = config(sandbox="copilot")
        present = {"bwrap", "slirp4netns", "copilot", "gh", "git", "uv"}
        which = lambda c: c if c in present else None
        self.assertEqual(aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1), agents_dir=self.none, auth=lambda: []), [])
        present.discard("uv")   # ADR-0085: each session's Python is a uv venv
        self.assertTrue(any(p.startswith("uv ") for p in aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1),
                                                                     agents_dir=self.none, auth=lambda: [])))
        present.add("uv")
        self.assertTrue(any("bubblewrap" in p for p in aw.preflight(cfg, which=which, version=lambda c: (0, 4, 0), auth=lambda: [])))
        present.discard("slirp4netns")
        self.assertTrue(any("slirp4netns" in p for p in aw.preflight(cfg, which=which, version=lambda c: (0, 11, 1), auth=lambda: [])))
        self.assertTrue(any("worker_id" in p for p in aw.preflight(config(worker_id="Bad ID", sandbox="copilot"), which=which,
                                                                  version=lambda c: (0, 11, 1), auth=lambda: [])))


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

    def test_the_session_limit_is_minutes_or_unlimited(self):
        for given, want in [("unlimited", "unlimited"), ("Unlimited", "unlimited"), ("0", "unlimited"),
                            ("none", "unlimited"), ("240", 240)]:
            cfg, _, _ = self.run_configure({"session_minutes": given})
            self.assertEqual(cfg["session_minutes"], want)
            self.assertEqual(aw.load_config(str(self.path))["session_minutes"], want)
        with self.assertRaises(SystemExit) as e:
            self.run_configure({"session_minutes": "forever"})
        self.assertIn("or unlimited", str(e.exception))
        self.assertIsNone(aw.deadline_for({"session_minutes": "unlimited"}, T0))
        self.assertEqual(aw.deadline_for({"session_minutes": 30}, T0), T0 + dt.timedelta(minutes=30))
        bad = aw.preflight(config(session_minutes="forever"), which=lambda c: c, version=lambda c: (0, 11, 1),
                           agents_dir=self.path.parent / "none", auth=lambda: [])
        self.assertTrue(any("session_minutes" in p for p in bad))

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


class WrapperUpdateTest(unittest.TestCase):
    """WSL, 2026-12-20: `afs-worker update afs-worker-v0.3.11` looked for afs-worker-vafs-worker-v0.3.11, printed
    `release not found` and still exited 0."""

    def run_update(self, arg, gh_exit):
        import os as _os
        import subprocess as _sp
        import tempfile as _tf
        d = pathlib.Path(_tf.mkdtemp())
        log = d / "gh.log"
        (d / "gh").write_text(f"#!/bin/sh\necho \"$*\" >> {log}\nexit {gh_exit}\n")
        (d / "gh").chmod(0o755)
        env = dict(_os.environ, PATH=f"{d}:{_os.environ['PATH']}", AFS_WORKER_HOME=str(d / "home"))
        r = _sp.run(["bash", str(ROOT / "tools/afs-worker.sh"), "update", arg], env=env, capture_output=True, text=True)
        return r, log.read_text() if log.exists() else ""

    def test_any_spelling_of_the_version_names_the_same_tag(self):
        for arg in ("0.3.11", "v0.3.11", "afs-worker-v0.3.11"):
            with self.subTest(arg=arg):
                r, calls = self.run_update(arg, 1)
                self.assertIn("release download afs-worker-v0.3.11 ", calls)

    def test_a_missing_release_fails(self):
        r, _ = self.run_update("9.9.9", 1)
        self.assertEqual(r.returncode, 1)
        self.assertIn("release afs-worker-v9.9.9 not found", r.stderr)


class StoppedSessionTest(unittest.TestCase):
    """DR-04 (continuous loop, time limit): the agent's `afs-run ... sleep 480` ran in a session of its own and
    outlived the stop; and the stopped session left no cost record."""

    def test_a_stop_also_ends_what_escaped_the_group_and_nothing_else(self):
        import os as _os
        import subprocess as _sp
        import time as _t
        token = "t0k" + str(_os.getpid())
        env = dict(_os.environ, AFS_SESSION_TOKEN=token)
        # the session: its own process group, which starts a command in a session of its own (as Copilot's shell does)
        session = _sp.Popen(["bash", "-c", "setsid sleep 300 & sleep 300"], env=env, start_new_session=True)
        bystander = _sp.Popen(["sleep", "300"], start_new_session=True)
        try:
            _t.sleep(0.5)
            procs = aw.Procs()
            marked = procs.marked(token)
            self.assertGreaterEqual(len(marked), 3, "bash, its sleep, and the escaped sleep")
            self.assertNotIn(bystander.pid, marked)
            procs.children[session.pid] = session
            procs.stop(session.pid, procs.start_time(session.pid), grace=2, token=token)
            _t.sleep(0.3)
            self.assertEqual(procs.marked(token), [], "nothing of the session is left")
            self.assertIsNone(bystander.poll(), "a process without the token is left alone")
        finally:
            bystander.kill()
            for pid in aw.Procs.marked(token):
                _os.kill(pid, 9)

    def test_the_stopped_sessions_cost_is_recorded_from_copilots_own_log(self):
        import json as _json
        import tempfile as _tf
        tmp = pathlib.Path(_tf.mkdtemp())
        ws = tmp / "work/o__r/DR-04-1"
        (ws / ".migration/harness/tools").mkdir(parents=True)
        (ws / ".migration/harness/tools/afs-cost-hook").write_text(
            "import json, pathlib, sys\np = json.load(sys.stdin)\n"
            "pathlib.Path('.migration/costs').mkdir(parents=True, exist_ok=True)\n"
            "pathlib.Path('.migration/costs/' + p['sessionId'] + '.json').write_text(json.dumps(p))\n")
        home = tmp / "copilot"
        for sid, text in (("other", "/elsewhere"), ("abc", f"{{\"cwd\": \"{ws.resolve()}\"}}")):
            (home / "session-state" / sid).mkdir(parents=True)
            (home / "session-state" / sid / "events.jsonl").write_text(text + "\n")
        pushed = []
        real_push, real_home = aw.push_cost_records, os.environ.get("COPILOT_HOME")
        aw.push_cost_records = lambda w: pushed.append(w) or "pushed afs/costs/abc"
        os.environ["COPILOT_HOME"] = str(home)
        try:
            note = aw.record_stopped_session({"workspace": str(ws), "launched_at": "2020-01-01T00:00:00+00:00"})
        finally:
            aw.push_cost_records = real_push
            if real_home is None:
                os.environ.pop("COPILOT_HOME", None)
            else:
                os.environ["COPILOT_HOME"] = real_home
        self.assertEqual(note, "recorded the stopped session abc; pushed afs/costs/abc")
        record = _json.loads((ws / ".migration/costs/abc.json").read_text())
        self.assertTrue(record["transcriptPath"].endswith("session-state/abc/events.jsonl"))
        self.assertEqual(pushed, [str(ws)])

    def test_the_worker_stops_through_one_path_that_sweeps_and_records(self):
        text = (ROOT / "tools/afs-worker").read_text()
        self.assertEqual(text.count("self.procs.stop("), 1, "every stop goes through stop_session")
        self.assertIn('("AFS_SESSION_TOKEN", rec.get("session_token")', text)


class FollowsWhatTheMachineCanRun(unittest.TestCase):
    """ADR-0110 for local workers (M7: a local Planner couldn't start on an ARM machine: setup insisted on SQL
    Server)."""

    def ws(self):
        d = pathlib.Path(tempfile.mkdtemp())
        tools = d / ".migration/harness/tools"
        tools.mkdir(parents=True)
        (tools / "afs-session-setup").write_text((ROOT / "tools/afs-session-setup").read_text())
        (tools / "afs-services").write_text((ROOT / "tools/afs-services").read_text())
        return d

    def test_a_role_that_runs_no_tests_gets_no_services(self):
        ws = self.ws()
        self.assertFalse(aw.role_needs_services(ws, "afs-planner"))
        self.assertTrue(aw.role_needs_services(ws, "afs-migrator"))
        logs = ws / "logs"
        logs.mkdir()
        cmd = aw.session_setup(ws, logs, needs_services=False)["command"]
        self.assertNotIn("all", cmd)
        self.assertNotIn("services", cmd)
        self.assertIn("tools", cmd)
        self.assertIn("all", aw.session_setup(ws, logs)["command"])

    def test_the_clones_repo_is_read_from_origin_for_the_issue_check(self):
        d = pathlib.Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/dotnet-target.git"], cwd=d, check=True)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(aw.clone_repo(), "o/dotnet-target")
        finally:
            os.chdir(cwd)
