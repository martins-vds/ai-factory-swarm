"""tools/afs-cost-hook (ADR-0021 phase 1): token usage from a Copilot session log into a cost record."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HOOK = pathlib.Path(__file__).resolve().parent.parent / "tools/afs-cost-hook"


def run(cwd, payload, env_extra=None, event="sessionEnd"):
    env = {k: v for k, v in os.environ.items()
           if k not in ("GITHUB_COPILOT_GIT_TOKEN", "COPILOT_AGENT_PROMPT", "GITHUB_ACTIONS", "RUNNER_TEMP")}
    env.setdefault("AFS_COST_GRACE", "0")
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(HOOK), "--event", event], cwd=cwd, input=json.dumps(payload),
                          capture_output=True, text=True, env=env)


def log(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


class CostHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, sid):
        return json.loads((self.dir / ".migration/costs" / f"{sid}.json").read_text())

    def test_shutdown_model_metrics_are_authoritative(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "session.start", "data": {}},
            {"type": "assistant.message", "data": {"outputTokens": 5}},
            {"type": "session.shutdown", "data": {"totalPremiumRequests": 1, "totalApiDurationMs": 900, "modelMetrics": {
                "claude-sonnet-4.6": {"requests": {"count": 12}, "usage": {
                    "inputTokens": 1000, "outputTokens": 200, "cacheReadTokens": 700, "cacheWriteTokens": 50}}}}}])
        r = run(self.dir, {"sessionId": "s1", "transcriptPath": str(t)})
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record("s1")
        self.assertEqual(rec["usage_source"], "session.shutdown.modelMetrics")
        self.assertEqual(rec["models"]["claude-sonnet-4.6"], {"input": 1000, "output": 200, "cache_read": 700,
                                                             "cache_write": 50, "reasoning": 0, "requests": 12})
        self.assertEqual(rec["totalPremiumRequests"], 1)
        self.assertEqual(rec["diagnostics"]["event_types"]["assistant.message"], 1)
        self.assertEqual(rec["surface"], "local")

    def test_a_stopped_session_counts_its_usage_records(self):
        """DR-04: a session stopped at its time limit has no shutdown, checkpoint or exit summary, but its log has
        one session.usage_record per model call, with the credits."""
        def rec(nano, inp, out):
            return {"type": "session.usage_record", "timestamp": "2026-12-20T23:30:20.000Z", "data": {"usage": {
                "model": "gpt-6.1-terra", "inputTokens": inp, "outputTokens": out, "cacheReadTokens": 10,
                "aiCreditsStatus": "complete", "copilotUsage": {"totalNanoAiu": nano}}}}
        home = self.dir / "copilot"
        t = log(home / "session-state/1f5bc4df/events.jsonl", [
            {"type": "session.start", "timestamp": "2026-12-20T23:30:11.087Z", "data": {}},
            {"type": "assistant.message", "timestamp": "2026-12-20T23:30:15.000Z", "data": {"outputTokens": 40}},
            rec(1_000_000_000, 100, 40), rec(1_287_810_000, 200, 60),
            {"type": "tool.execution_start", "timestamp": "2026-12-20T23:30:38.332Z", "data": {}}])
        r = run(self.dir, {"sessionId": "1f5bc4df", "transcriptPath": str(t),
                           "stoppedAt": "2026-12-20T23:35:21.000+00:00"}, event="stopped")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.record("1f5bc4df")
        self.assertEqual(got["usage_source"], "session.usage_record")
        self.assertEqual(got["models"]["gpt-6.1-terra"],
                         {"input": 300, "output": 100, "cache_read": 20, "cache_write": 0, "reasoning": 0, "requests": 2})
        self.assertEqual(got["usage_records"]["credits"], 2.2878)
        self.assertEqual(got["usage_records"]["status"], ["complete"])
        self.assertFalse(got["usage_records"]["verified"])
        self.assertEqual((got["stopped_at"], got["ended_at"]), ("2026-12-20T23:35:21.000+00:00",) * 2,
                         "the session held its ticket until the stop, not until its last event")
        self.assertEqual(got["log"], "session-state/1f5bc4df/events.jsonl", "no local home folder in the record")
        self.assertNotIn(str(self.dir), json.dumps(got.get("log")))

    def test_sub_agent_stops_update_the_one_session_record(self):
        t = log(self.dir / "session-state/sess-1/events.jsonl", [
            {"type": "assistant.message", "data": {"outputTokens": 5, "model": "m"}}])
        run(self.dir, {"sessionId": "call_abc", "transcriptPath": str(t)}, event="agentStop")
        log(t, [{"type": "assistant.message", "data": {"outputTokens": 5, "model": "m"}},
                {"type": "assistant.message", "data": {"outputTokens": 7, "model": "m"}}])
        run(self.dir, {"sessionId": "sess-1", "transcriptPath": str(t)}, event="sessionEnd")
        files = sorted(p.name for p in (self.dir / ".migration/costs").iterdir())
        self.assertEqual(files, ["sess-1.json"], "one record per session, whatever id the payload carries")
        rec = self.record("sess-1")
        self.assertEqual((rec["event"], rec["models"]["m"]["output"]), ("sessionEnd", 12), "the last snapshot wins")

    def test_a_resumed_session_never_rewrites_its_committed_record(self):
        """M7 run 57: the orchestrator's resumed session rewrote its committed record, and the modified record on its
        handoff branch failed afs-preflight's append-only check (ADR-0021)."""
        git = lambda *a: subprocess.run(["git", *a], cwd=self.dir, check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
        t = log(self.dir / "session-state/sess-1/events.jsonl", [
            {"type": "assistant.message", "data": {"outputTokens": 5, "model": "m"}}])
        run(self.dir, {"sessionId": "sess-1", "transcriptPath": str(t)}, event="agentStop")
        git("add", ".migration")
        git("-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "-m", "record")
        committed = (self.dir / ".migration/costs/sess-1.json").read_text()
        for n in (7, 9):                                   # two more stops in the resumed session
            log(t, [{"type": "assistant.message", "data": {"outputTokens": n, "model": "m"}}])
            run(self.dir, {"sessionId": "sess-1", "transcriptPath": str(t)}, event="agentStop")
        self.assertEqual((self.dir / ".migration/costs/sess-1.json").read_text(), committed)
        extra = sorted((self.dir / ".migration/costs").glob("sess-1.*.json"))
        self.assertEqual(len(extra), 1, "one untracked snapshot for the rest of the session")
        self.assertEqual(json.loads(extra[0].read_text())["models"]["m"]["output"], 9)

    def test_record_lists_the_harness_tools_the_session_ran(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "tool.execution_complete", "data": {"result": {"content": "ok\nAFS-TOOL validate.py exit=0\n"}}},
            {"type": "tool.execution_complete", "data": {"result": {"content": "AFS-TOOL check_inputs.py exit=1"}}},
            {"type": "tool.execution_complete", "data": {"result": {"content": "AFS-TOOL validate.py exit=0"}}}])
        run(self.dir, {"sessionId": "h1", "transcriptPath": str(t)})
        self.assertEqual(self.record("h1")["harness_tools"], [
            {"tool": "check_inputs.py", "exit": 1, "count": 1}, {"tool": "validate.py", "exit": 0, "count": 2},
            {"tool": "afs-cost-hook", "exit": 0, "count": 1}])

    def test_record_names_the_agent_and_the_skills_it_loaded_without_their_content(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "subagent.selected", "data": {"agentName": "afs-migrator", "tools": ["*"]}},
            {"type": "skill.invoked", "data": {"name": "afs-migration-contract", "content": "SECRET BODY"}},
            {"type": "skill.invoked", "data": {"name": "tdd", "content": "x"}},
            {"type": "skill.invoked", "data": {"name": "afs-migration-contract", "content": "y"}}])
        run(self.dir, {"sessionId": "s1", "transcriptPath": str(t)})
        rec = self.record("s1")
        self.assertEqual(rec["agent"], "afs-migrator")
        self.assertEqual(rec["skills_invoked"], [{"skill": "afs-migration-contract", "count": 2},
                                                 {"skill": "tdd", "count": 1}])
        self.assertNotIn("SECRET BODY", json.dumps(rec))

    def test_partial_record_names_the_model_and_coding_agent_does_not_wait(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "session.start", "data": {"selectedModel": "claude-x"}},
            {"type": "assistant.message", "data": {"outputTokens": 5, "model": "claude-y"}},
            {"type": "assistant.message", "data": {"outputTokens": 7}}])
        env = {k: v for k, v in os.environ.items() if k != "AFS_COST_GRACE"}
        r = subprocess.run([sys.executable, str(HOOK), "--event", "sessionEnd"], cwd=self.dir, capture_output=True,
                           text=True, input=json.dumps({"sessionId": "m1", "transcriptPath": str(t)}),
                           env={**env, "GITHUB_ACTIONS": "true"}, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record("m1")
        self.assertEqual(rec["models"]["claude-y"]["output"], 5, "a message's own model")
        self.assertEqual(rec["models"]["claude-x"]["output"], 7, "else the session's selected model")
        self.assertNotIn("unknown", rec["models"])
        self.assertTrue(str(rec["shutdown_wait_s"]).startswith("skipped"))

    def test_time_window_data_keys_and_runner_surface(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "session.start", "timestamp": "2026-11-02T21:36:40Z", "data": {"selectedModel": "m", "cwd": "/x"}},
            {"type": "assistant.message", "timestamp": "2026-11-02T22:12:00Z", "data": {"outputTokens": 9}}])
        run(self.dir, {"sessionId": "w1", "transcriptPath": str(t)}, {"GITHUB_ACTIONS": "true"})
        rec = self.record("w1")
        self.assertEqual((rec["started_at"], rec["ended_at"]), ("2026-11-02T21:36:40Z", "2026-11-02T22:12:00Z"))
        self.assertEqual(rec["diagnostics"]["data_keys"]["session.start"], ["cwd", "selectedModel"])
        self.assertEqual(rec["surface"], "coding-agent")

    def test_per_call_usage_then_output_only_fallbacks(self):
        home = self.dir / "home"
        log(home / "session-state/s2/events.jsonl", [
            {"type": "assistant.usage", "data": {"model": "gpt-5", "inputTokens": 10, "outputTokens": 3}},
            {"type": "assistant.usage", "data": {"model": "gpt-5", "inputTokens": 20, "outputTokens": 4}}])
        run(self.dir, {"session_id": "s2"}, {"COPILOT_HOME": str(home)})          # VS Code payload shape
        rec = self.record("s2")
        self.assertEqual(rec["usage_source"], "assistant.usage")
        self.assertEqual(rec["models"]["gpt-5"]["input"], 30)
        self.assertEqual(rec["models"]["gpt-5"]["requests"], 2)
        log(home / "session-state/s3/events.jsonl", [
            {"type": "session.model_change", "data": {"newModel": "m1"}},
            {"type": "assistant.message", "data": {"outputTokens": 7}}])
        run(self.dir, {"sessionId": "s3"}, {"COPILOT_HOME": str(home)})
        rec = self.record("s3")
        self.assertIn("partial", rec["usage_source"])
        self.assertEqual(rec["models"]["m1"]["output"], 7)

    def test_the_usage_checkpoint_is_kept_as_unverified_credits(self):
        t = log(self.dir / "t/events.jsonl", [
            {"type": "assistant.message", "data": {"outputTokens": 5, "model": "m"}},
            {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 1200000000, "totalPremiumRequests": 3}},
            {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 4560000000, "totalPremiumRequests": 7}}])
        run(self.dir, {"sessionId": "s9", "transcriptPath": str(t)})
        self.assertEqual(self.record("s9")["usage_checkpoint"],
                         {"nano_aiu": 4560000000, "premium_requests": 7, "credits": 4.56, "verified": False,
                          "source": "session.usage_checkpoint (undocumented)"})
        t2 = log(self.dir / "t2/events.jsonl", [{"type": "assistant.message", "data": {"outputTokens": 5}}])
        run(self.dir, {"sessionId": "s10", "transcriptPath": str(t2)})
        self.assertNotIn("usage_checkpoint", self.record("s10"))

    def test_activity_lists_what_the_agent_ran_redacted_and_capped(self):
        events = [
            {"type": "tool.execution_start", "timestamp": "2026-12-18T21:00:01Z",
             "data": {"toolName": "bash", "arguments": {"command": "export GH_TOKEN=ghp_abcdefghijklmnop\ngit push"}}},
            {"type": "tool.execution_start", "timestamp": "2026-12-18T21:00:02Z",
             "data": {"toolName": "edit", "arguments": {"path": "src/holds/views.py", "new_str": "secret code body"}}},
            {"type": "tool.execution_start", "timestamp": "2026-12-18T21:00:03Z",
             "data": {"toolName": "github-mcp", "mcpToolName": "create_pull_request", "arguments": {"title": "x"}}}]
        t = log(self.dir / "t/events.jsonl", events)
        run(self.dir, {"sessionId": "s11", "transcriptPath": str(t)})
        rec = self.record("s11")
        self.assertEqual(rec["activity"], [
            {"at": "2026-12-18T21:00:01Z", "tool": "bash", "detail": "export GH_TOKEN=*** git push"},
            {"at": "2026-12-18T21:00:02Z", "tool": "edit", "detail": "src/holds/views.py"},
            {"at": "2026-12-18T21:00:03Z", "tool": "create_pull_request"}])
        self.assertEqual(rec["tool_counts"], {"bash": 1, "edit": 1, "create_pull_request": 1})
        self.assertNotIn("secret code body", json.dumps(rec), "file contents are never copied")
        many = [{"type": "tool.execution_start", "timestamp": f"t{i}", "data": {"toolName": "view",
                                                                                 "arguments": {"path": f"f{i}"}}}
                for i in range(350)]
        log(t, many)
        run(self.dir, {"sessionId": "s12", "transcriptPath": str(t)})
        rec = self.record("s12")
        self.assertEqual((len(rec["activity"]), rec["activity_truncated"], rec["activity"][-1]["detail"]),
                         (300, 50, "f349"))

    def test_never_fails_the_session(self):
        r = run(self.dir, {"sessionId": "s4"}, {"COPILOT_HOME": str(self.dir / "empty")})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.record("s4")["models"], {})
        bad = subprocess.run([sys.executable, str(HOOK), "--event", "agentStop"], cwd=self.dir, input="not json",
                             capture_output=True, text=True, env={**os.environ, "COPILOT_HOME": str(self.dir / "x")})
        self.assertEqual(bad.returncode, 0)

    def test_waits_for_the_shutdown_line_written_after_the_hook_starts(self):
        t = log(self.dir / "t/events.jsonl", [{"type": "assistant.message", "data": {"outputTokens": 5}}])
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "RUNNER_TEMP")}
        env["AFS_COST_GRACE"] = "10"
        proc = subprocess.Popen([sys.executable, str(HOOK), "--event", "agentStop"], cwd=self.dir, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        proc.stdin.write(json.dumps({"sessionId": "late", "transcriptPath": str(t)}))
        proc.stdin.close()
        import time
        time.sleep(1.0)
        with t.open("a") as f:      # the CLI appends its totals ~1s after agentStop
            f.write(json.dumps({"type": "session.shutdown", "data": {"modelMetrics": {
                "gpt-6.1-sol": {"usage": {"inputTokens": 567000, "cacheReadTokens": 283000, "outputTokens": 645}}}}}) + "\n")
        self.assertEqual(proc.wait(timeout=20), 0)
        rec = self.record("late")
        self.assertEqual(rec["usage_source"], "session.shutdown.modelMetrics")
        self.assertEqual(rec["models"]["gpt-6.1-sol"]["input"], 567000)
        self.assertGreater(rec["shutdown_wait_s"], 0)

if __name__ == "__main__":
    unittest.main()
