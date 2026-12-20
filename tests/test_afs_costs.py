"""tools/afs-costs (ADR-0021 phase 1.1): billed usage attributed to harness sessions, clearly as an estimate."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

TOOL = pathlib.Path(__file__).resolve().parent.parent / "tools/afs-costs"


def run(cwd, *args, env=None):
    e = {k: v for k, v in os.environ.items() if k not in ("BILLING_READ_TOKEN", "GITHUB_REPOSITORY")}
    e.update(env or {})
    return subprocess.run([sys.executable, str(TOOL), *args], cwd=cwd, capture_output=True, text=True, env=e)


class CostsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        c = self.dir / ".migration/costs"
        (c / "billing").mkdir(parents=True)
        for sid, branch, out in (("a", "copilot/tc-15-accept", 3000), ("b", "copilot/tc-15c-raise", 1000),
                                 ("c", "main", 0)):
            (c / f"{sid}.json").write_text(json.dumps({
                "schema": "afs-cost/1", "session_id": sid, "branch": branch, "ended_at": "2026-11-02T22:12:00Z",
                "models": {"unknown": {"output": out}}, "usage_source": "assistant.message (output only, partial)"}))
        (c / "billing/2026-11-02.json").write_text(json.dumps({
            "date": "2026-11-02",
            "ai_credits": [{"product": "Copilot", "sku": "Copilot coding agent AI Credits", "unitType": "credits",
                            "grossQuantity": 800, "netQuantity": 800},
                           {"product": "Copilot", "sku": "Copilot AI Credits", "unitType": "credits",
                            "grossQuantity": 200, "netQuantity": 200}],
            "usage": [{"product": "Actions", "quantity": 95, "repositoryName": "o/pilot"},
                      {"product": "Actions", "quantity": 40, "repositoryName": "o/other"}]}))
        (c / "not-a-record.json").write_text("{}")

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_shares_agent_credits_by_output_tokens(self):
        r = run(self.dir, "report", env={"GITHUB_REPOSITORY": "o/pilot"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| 2026-11-02 | 3 | 4,000 | 1,000 | 800 | 95 |", r.stdout)
        self.assertIn("| TC-15 | 1 | 3,000 | 600 | $6.00 |", r.stdout)
        self.assertIn("| TC-15c | 1 | 1,000 | 200 | $2.00 |", r.stdout)
        self.assertIn("| unattributed | 1 | 0 | 0 | $0.00 |", r.stdout)
        self.assertIn("**estimates**", r.stdout)
        self.assertIn("AFS-RESULT gate=costs sessions=3 billed_days=1 credits=1000 agent_credits=800 actions_minutes=95",
                      r.stdout)

    def test_overlapping_records_of_one_session_count_once(self):
        c = self.dir / ".migration/costs"
        for sid, out, at in (("call_x", 500, "2026-11-02T22:00:00+00:00"), ("s9", 900, "2026-11-02T22:05:00+00:00")):
            (c / f"{sid}.json").write_text(json.dumps({
                "schema": "afs-cost/1", "session_id": sid, "branch": "copilot/tc-15d-x", "recorded_at": at,
                "log": "/runner/.copilot/session-state/s9/events.jsonl", "ended_at": "2026-11-02T22:05:00Z",
                "models": {"m": {"output": out}}}))
        r = run(self.dir, "report", env={"GITHUB_REPOSITORY": "o/pilot"})
        self.assertIn("| TC-15d | 1 | 900 |", r.stdout, "the latest snapshot of the session, once")
        self.assertIn("sessions=4", r.stdout)

    def checkpoints(self, credits):
        c = self.dir / ".migration/costs"
        for sid, value in zip("abc", credits):
            rec = json.loads((c / f"{sid}.json").read_text())
            if value is None:
                rec.pop("usage_checkpoint", None)
            else:
                rec["usage_checkpoint"] = {"credits": value, "verified": False}
            (c / f"{sid}.json").write_text(json.dumps(rec))

    def verdict(self, *args):
        r = run(self.dir, "verify", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads((self.dir / ".migration/costs/billing/verdicts.json").read_text())
        return r, doc["days"]["2026-11-02"]

    def test_a_day_whose_session_credits_match_the_bill_is_verified(self):
        self.checkpoints([500, 260, 0])                       # 760 of the agent SKU's 800: within 10%
        r, day = self.verdict()
        self.assertTrue(day["verified"], day)
        self.assertEqual((day["session_credits"], day["billed_agent_credits"], day["ratio"]), (760, 800, 0.95))
        self.assertIn("AFS-RESULT gate=costs-verify days=1 verified=1", r.stdout)

    def test_a_mismatch_or_a_missing_checkpoint_stays_unverified(self):
        self.checkpoints([300, 100, 0])                       # half the bill: usage outside the harness, or a wrong unit
        _, day = self.verdict()
        self.assertFalse(day["verified"])
        self.assertIn("50% of the bill", day["reason"])
        self.checkpoints([500, 260, None])
        _, day = self.verdict()
        self.assertFalse(day["verified"])
        self.assertEqual(day["reason"], "1 session(s) with no credits of their own")
        self.checkpoints([300, 100, 0])
        _, day = self.verdict("--tolerance", "0.6")
        self.assertTrue(day["verified"], "the tolerance is the operator's call")

    def test_a_local_session_counts_with_copilots_summary_and_two_figures_are_cross_checked(self):
        # local sessions' logs carry no usage checkpoint: Copilot CLI's exit summary is their figure (ADR-0082)
        self.checkpoints([500, 260, None])
        c = self.dir / ".migration/costs"
        rec = json.loads((c / "c.json").read_text())
        rec["copilot_summary"] = {"ai_credits": 40.0, "verified": False}
        (c / "c.json").write_text(json.dumps(rec))
        rec = json.loads((c / "a.json").read_text())
        rec["copilot_summary"] = {"ai_credits": 500.2, "verified": False}      # within 5% of its checkpoint
        (c / "a.json").write_text(json.dumps(rec))
        r, day = self.verdict()
        self.assertTrue(day["verified"], day)
        self.assertEqual(day["session_credits"], 800)
        doc = json.loads((c / "billing/verdicts.json").read_text())["sessions"]
        by_source = {v["source"]: v for v in doc.values()}
        self.assertEqual(by_source["copilot_summary"]["credits"], 40.0)
        self.assertEqual(by_source["copilot_summary"]["usd"], 0.4, "a credit is a cent")
        self.assertEqual(sorted(str(v["cross_checked"]) for v in doc.values()), ["None", "None", "True"])
        self.assertIn("cross_checked=1 agree=1", r.stdout)

    def test_verdicts_are_not_read_as_a_billing_day(self):
        self.checkpoints([500, 260, 0])
        self.verdict()
        r = run(self.dir, "report", env={"GITHUB_REPOSITORY": "o/pilot"})
        self.assertIn("billed_days=1", r.stdout)

    def test_fetch_without_config_or_token_only_warns(self):
        (self.dir / ".migration/profile.yaml").write_text("harness_version: 0.2.0\n")
        r = run(self.dir, "fetch", "--date", "2026-11-02")
        self.assertEqual(r.returncode, 0)
        self.assertIn("No costs.billing", r.stdout)
        (self.dir / ".migration/profile.yaml").write_text("costs: {billing: {scope: user, account: someone}}\n")
        r = run(self.dir, "fetch", "--date", "2026-11-02")
        self.assertEqual(r.returncode, 0)
        self.assertIn("BILLING_READ_TOKEN is not set", r.stdout)


if __name__ == "__main__":
    unittest.main()


class UsageRecordCreditsTest(unittest.TestCase):
    """DR-04: a stopped local session's credits come from its usage records, the only figure it has."""

    def test_usage_records_are_the_fallback_after_the_checkpoint(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_costs_ur", str(TOOL))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_costs_ur", loader))
        loader.exec_module(m)
        self.assertEqual(m.session_credits({"usage_records": {"credits": 2.2878}}), (2.2878, "usage_records"))
        self.assertEqual(m.session_credits({"usage_checkpoint": {"credits": 3.0}, "usage_records": {"credits": 2.0}}),
                         (3.0, "usage_checkpoint"))
        self.assertTrue(m.cross_check({"usage_records": {"credits": 15.37}, "copilot_summary": {"ai_credits": 15.37}}))
