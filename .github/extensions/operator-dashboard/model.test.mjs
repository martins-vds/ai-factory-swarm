import assert from "node:assert/strict";
import test from "node:test";
import { classify, costTotals, lanes, safeGitHubUrl, sessionKey, splitSessions, waited } from "./model.mjs";
import { startServer } from "./server.mjs";

const now = Date.parse("2026-11-18T12:00:00Z");
const ago = minutes => new Date(now - minutes * 60_000).toISOString();
const running = (elapsed, commit) => ({
    kind: "cloud", status: "running", started_at: ago(elapsed), last_commit_at: commit == null ? null : ago(commit),
});

test("cloud session thresholds", () => {
    for (const [elapsed, commit, expected] of [
        [49, null, "running"], [50, null, "near limit"], [60, null, "near limit"],
        [61, 9, "near limit"], [61, 10, "over limit"],
    ]) assert.equal(classify(running(elapsed, commit), now), expected);
    for (const [elapsed, expected] of [[4, "starting"], [15, "no PR"]]) {
        assert.equal(classify({ kind: "cloud", status: "starting", started_at: ago(elapsed) }, now), expected);
    }
});

test("local sessions have no 60-minute limit; their lease says whether the worker is alive", () => {
    const local = over => ({ kind: "local", status: "running", started_at: ago(600), ...over });
    assert.equal(classify(local({ lease_expires_at: ago(-10) }), now), "running");
    assert.equal(classify(local({ lease_expires_at: ago(5) }), now), "lease expired");
    assert.equal(classify(local({ status: "lapsed" }), now), "lease lapsed");
    assert.equal(classify(local({ status: "queued" }), now), "queued");
    assert.equal(classify(local({ status: "finished", outcome: "delivered" }), now), "delivered");
    assert.equal(classify(local({ status: "finished", outcome: "handoff" }), now), "handed off");
});

test("finished within 7 days, newest first", () => {
    const finished = n => ({ status: "finished", finished_at: ago(n) });
    const active = running(50);
    assert.deepEqual(splitSessions([finished(10080), finished(10081), active, finished(5)], now),
        { active: [active], finished: [finished(5), finished(10080)] });
});

test("timeline lanes: the cloud first, then workers; clipped to 24 hours; queued sessions have no bar", () => {
    const row = (where, started, finished, extra = {}) => ({ repo: "o/r", issue: started, where, started_at: ago(started),
        finished_at: finished == null ? null : ago(finished), status: finished == null ? "running" : "finished", ...extra });
    const result = lanes([row("wsl-b", 60, 30), row("cloud", 2000, 1300), row("cloud", 120, null), row("wsl-a", 3000, 2000),
        row("local", 5, null, { status: "queued" })], now);
    assert.deepEqual(result.map(([lane, bars]) => [lane, bars.length]), [["Cloud", 2], ["wsl-b", 1]]);
    assert.equal(result[0][1][0].start, now - 1440 * 60_000, "a bar that began before the window starts at its edge");
});

test("overlapping sessions in one lane get their own track", () => {
    const row = (issue, started, finished) => ({ repo: "o/r", issue, where: "wsl-a", started_at: ago(started),
        finished_at: finished == null ? null : ago(finished), status: finished == null ? "running" : "finished" });
    const [[, bars]] = lanes([row(1, 140, null), row(2, 95, 40), row(3, 30, 10)], now);
    assert.deepEqual(bars.map(b => [b.row.issue, b.track]), [[1, 0], [2, 1], [3, 1]]);
});

test("waiting time: hours under a day, then days", () => {
    assert.equal(waited(ago(120), now), "2.0 h");
    assert.equal(waited(ago(3 * 1440), now), "3.0 d");
});

test("cost totals keep verified, unverified and unpriced apart", () => {
    const f = (day, agent, cost) => ({ repo: "o/r", issue: 1, where: "cloud", finished_at: `${day}T10:00:00Z`, agent, cost });
    const rows = [f("2026-12-18", "afs-migrator", { credits: 3, verified: true, output_tokens: 100 }),
        f("2026-12-18", "afs-verifier", { credits: 2, verified: false, output_tokens: 50 }),
        f("2026-12-17", "afs-migrator", null)];
    assert.deepEqual(costTotals(rows, "day"), [
        { key: "2026-12-18", sessions: 2, verified: 3, unverified: 2, unpriced: 0, output: 150 },
        { key: "2026-12-17", sessions: 1, verified: 0, unverified: 0, unpriced: 1, output: 0 }]);
    assert.deepEqual(costTotals(rows, "agent").map(g => [g.key, g.sessions]), [["afs-migrator", 2], ["afs-verifier", 1]]);
});

test("a session key is a safe fragment", () => {
    assert.equal(sessionKey({ repo: "martins-vds/ai-factory.x", issue: 7, started_at: ago(0) }),
        `session-martins-vds-ai-factory-x-7-${now}`);
});

test("only plain GitHub HTTPS links are clickable", () => {
    assert.equal(safeGitHubUrl("https://github.com/org/repo/pull/1"), "https://github.com/org/repo/pull/1");
    for (const url of ["https://github.com.evil.example", "javascript:void(0)", "http://github.com", "https://u@github.com"]) {
        assert.equal(safeGitHubUrl(url), null);
    }
});

test("canvas serves an instance-scoped read-only page", async t => {
    const { server, url } = await startServer();
    t.after(() => server.close());
    const page = await fetch(url);
    assert.equal(page.status, 200);
    assert.match(await page.text(), /Operator dashboard/);
    assert.match(page.headers.get("content-security-policy"), /connect-src 'self'/);
    assert.equal((await fetch(new URL("dashboard.mjs", url))).status, 200);
    assert.equal((await fetch(new URL("/data", url))).status, 404);
    assert.equal((await fetch(new URL("data", url), { method: "POST" })).status, 404);
});
