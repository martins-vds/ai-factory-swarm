import assert from "node:assert/strict";
import { rm } from "node:fs/promises";
import { setTimeout as sleep } from "node:timers/promises";
import {
    After, AfterAll, Before, BeforeAll, Given, Then, When, setDefaultTimeout, setWorldConstructor,
} from "@cucumber/cucumber";
import { chromium } from "playwright";
import { startServer } from "../../.github/extensions/operator-dashboard/server.mjs";
import { DashboardWorld, base, bot, cloudRepo, github, list, repos, snapshotFiles } from "./world.mjs";

setDefaultTimeout(20_000);
setWorldConstructor(DashboardWorld);
let browser;
// CI installs Playwright's own browser; DASHBOARD_CHROME runs the suite with a browser already on the machine.
BeforeAll(async () => {
    browser = await chromium.launch(process.env.DASHBOARD_CHROME ? { executablePath: process.env.DASHBOARD_CHROME } : {});
});
AfterAll(async () => { await browser?.close(); });
Before(async function () { await this.init(); });
After(async function () {
    await this.page?.context().close();
    if (this.server) await new Promise(resolve => this.server.server.close(resolve));
    for (const [key, value] of Object.entries(this.originalEnv ?? {})) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
    }
    // A generator child can still be writing as the scenario ends (CI: ENOTEMPTY): retry the removal.
    if (this.dir) await rm(this.dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
});

async function open(world, includeLive = false, options = {}) {
    world.server = await startServer({ snapshotDir: world.snapshots, includeLive, ...options });
    world.page = await browser.newPage();
    world.page.on("request", r => world.network.push({ url: r.url(), method: r.method() }));
    await world.page.clock.install({ time: world.now + 1000 });
    await world.page.clock.setFixedTime(world.now);
    const data = world.page.waitForResponse(r => r.url() === `${world.server.url}data`);
    await world.page.goto(world.server.url);
    await data;
    await world.page.waitForFunction(() => document.querySelector("#connection").textContent === "");
}

async function nextPoll(world) {
    const data = world.page.waitForResponse(r => r.url() === `${world.server.url}data`);
    await world.page.clock.runFor(15_100);
    await data;
}

const isGenerated = async server => {
    const stop = Date.now() + 10_000;
    while (Date.now() < stop) {
        const status = (await server.status()).sessions;
        if (status.error) throw new Error(status.error);
        if (status.rows !== null) return;
        await sleep(25);
    }
    throw new Error("Live session generator did not publish data");
};

When("I open the dashboard", async function () { await open(this); });
When("I generate {string} and open the dashboard", async function (name) {
    await this.generate(name);
    await open(this);
});
When("I generate {string} and {string} and open the dashboard", async function (one, two) {
    await this.generate(one);
    await this.generate(two);
    await open(this);
});
When("I regenerate {string} and wait for the next poll", async function (name) {
    await this.generate(name);
    await nextPoll(this);
});
When("I wait for the next poll", async function () { await nextPoll(this); });
When("the dashboard polls GitHub through the local generator", async function () {
    await this.writeFixture();
    this.originalEnv = Object.fromEntries(Object.keys(this.env).map(key => [key, process.env[key]]));
    Object.assign(process.env, this.env);
    await open(this, true);
    await isGenerated(this.server);
    await nextPoll(this);
});
When("I choose manual refresh", async function () {
    await this.page.getByLabel("Refresh schedule").selectOption("manual");
});
async function observeRefresh(world) {
    if (world.refreshRequests) return;
    world.refreshRequests = [];
    await world.page.route(`${world.server.url}refresh`, async route => {
        world.refreshRequests.push(route.request().method());
        await route.fulfill({ status: 202, contentType: "application/json", body: "{}" });
    });
}
When("I refresh the dashboard", async function () {
    await observeRefresh(this);
    await this.page.getByRole("button", { name: "Refresh now" }).click();
});
When("I set refresh to every {int} minute", async function (minutes) {
    await observeRefresh(this);
    await this.page.getByLabel("Refresh schedule").selectOption("interval");
    await this.page.getByLabel("Interval in minutes").fill(String(minutes));
});
Then("both datasets refresh after {int} minute", async function (minutes) {
    await this.page.clock.runFor(minutes * 60_000 - 1000);
    assert.deepEqual(this.refreshRequests, []);
    const response = this.page.waitForResponse(r => r.url() === `${this.server.url}refresh`);
    await this.page.clock.runFor(1000);
    await response;
    assert.deepEqual(this.refreshRequests, ["POST"]);
});
Then("no automatic refresh occurs for {int} minutes", async function (minutes) {
    const count = this.refreshRequests.length;
    await this.page.clock.runFor(minutes * 60_000);
    assert.equal(this.refreshRequests.length, count);
});
Then("the interval is reported as invalid", async function () {
    await this.page.getByText("Enter a whole number from 1 to 1440 minutes.", { exact: true }).waitFor();
});
Then("a refresh of both datasets is requested", async function () {
    assert.deepEqual(this.refreshRequests, ["POST"]);
});
When("I open the dashboard with fixture generators", async function () {
    this.generated = { needs: 0, sessions: 0 };
    const generate = async name => {
        this.generated[name]++;
        return JSON.stringify({ rows: [], meta: [{ label: "Generated", value: new Date().toISOString() }] });
    };
    await open(this, true, { generate });
    const deadline = Date.now() + 2000;
    while ((this.generated.needs < 1 || this.generated.sessions < 1) && Date.now() < deadline) await sleep(20);
    assert.deepEqual(this.generated, { needs: 1, sessions: 1 });
    await nextPoll(this);
});
When("I click Refresh now", async function () {
    await this.page.getByRole("button", { name: "Refresh now" }).click();
});
Then("both generators run again", async function () {
    const deadline = Date.now() + 2000;
    while ((this.generated.needs < 2 || this.generated.sessions < 2) && Date.now() < deadline) await sleep(20);
    assert.deepEqual(this.generated, { needs: 2, sessions: 2 });
});

Then("{string} says {string}", async function (id, message) {
    await this.page.locator(`#${id}`).getByText(message, { exact: true }).first().waitFor({ timeout: 5000 });
});

const tables = { "active sessions": "active", "finished sessions": "finished", cost: "costs-data",
    "session activity": "detail-body" };
Then(/^the (active sessions|finished sessions|cost|session activity) table contains exactly:$/, async function (name, data) {
    const region = this.page.locator(`#${tables[name]}`);
    const headings = data.raw()[0];
    const expected = data.rows();
    await region.locator("tbody tr").first().waitFor();
    const tableRows = async () => region.evaluate((node, names) => [...node.querySelectorAll("table")].flatMap(table => {
        const labels = [...table.querySelectorAll("th")].map(th => th.textContent);
        return [...table.tBodies[0].rows].map(row => names.map(label =>
            row.cells[labels.indexOf(label)]?.innerText.trim().replace(/\s+/g, " ")));
    }), headings);
    let actual;
    const deadline = Date.now() + 2000;
    do {
        actual = await tableRows();
        if (JSON.stringify(actual) === JSON.stringify(expected)) break;
        await sleep(25);
    } while (Date.now() < deadline);
    assert.deepEqual(actual, expected);
});

// ---- needs ---------------------------------------------------------------------------------------------------

Given("{int} workflow runs on {string} in {string} have waited {int}, {int} and {int} days", function (count, branch, repo, a, b, c) {
    const days = [a, b, c];
    assert.equal(count, days.length);
    this.branch = { repo, branch };
    this.data(repo).runs = days.map(n => ({ head_branch: branch, created_at: this.ago(n * 1440), pull_requests: [] }));
});
Given(/^the branch has (a PR|no PR)$/, function (attachment) {
    if (attachment === "a PR") this.pull(this.branch.repo, 42, { branch: this.branch.branch, draft: true });
});
Given(/^"([^"]+)" has an open (ready|draft) PR (\d+)$/, function (repo, state, number) {
    this.pull(repo, Number(number), { draft: state === "draft" });
});
Given("its changed {string} at the PR head says {string}", function (suffix, content) {
    const { repo, row } = this.lastPull;
    const filename = `LL-02${suffix}`;
    this.data(repo).files[row.number] = [{ filename, status: "added" }];
    this.data(repo).contents[`${row.head.sha}:${filename}`] = content;
});
Given("ready PRs have these waiting ages:", function (rows) {
    for (const item of rows.hashes()) this.pull("ai-factory-swarm", Number(item.PR), { age: Number(item.days) * 1440 });
});
Given("local ticket {int} {string} was handed off {int} minutes ago", function (n, ticket, age) {
    this.localIssue(n, ticket, ["afs:worker:local", "afs:handoff"], [["afs:claimed", age + 30], ["afs:handoff", age]]);
});
Then("Needs shows one {string} row titled {string}", async function (kind, title) {
    const rows = this.page.locator("#needs-data tbody tr").filter({ hasText: kind });
    await rows.first().waitFor();
    assert.equal(await rows.count(), 1);
    await rows.getByRole("link", { name: title, exact: true }).waitFor();
    this.needsRow = rows.first();
});
Then("the row links to {string}", async function (url) {
    assert.equal(await this.needsRow.getByRole("link").getAttribute("href"), url);
});
Then("the row shows {string} and links to {string}", async function (age, url) {
    assert.equal(await this.needsRow.getByRole("link").getAttribute("href"), url);
    await this.needsRow.getByText(age, { exact: true }).waitFor();
});
Then("Needs has no {string} rows", async function (kind) {
    await this.page.locator("#needs-meta time").waitFor();
    assert.equal(await this.page.locator("#needs-data tbody tr").filter({ hasText: kind }).count(), 0);
});
Then("Needs shows the items in order {string}", async function (items) {
    await this.page.locator("#needs-data tbody tr").first().waitFor();
    assert.deepEqual(await this.page.locator("#needs-data tbody tr td:nth-child(3)").allTextContents(), list(items));
});
Then("their waiting times are {string}", async function (ages) {
    assert.deepEqual(await this.page.locator("#needs-data tbody tr td:nth-child(4)").allTextContents(), list(ages));
});

// ---- cloud sessions ------------------------------------------------------------------------------------------

Given("issue {int} is assigned to Copilot and has WIP PR {int} started {int} minutes ago", function (issue, number, age) {
    const pr = this.pull(cloudRepo, number, { title: "[WIP] Migrate LL-02", draft: true, age, author: bot, baseRef: base });
    this.issue(issue, age + 1, pr);
});
Given("issue {int} was assigned to Copilot {int} minutes ago with no PR", function (issue, age) {
    this.issue(issue, age);
});
Given("the PR head commit is {int} minutes old", function (age) {
    this.data().commits[this.lastPull.row.head.sha] = this.ago(age);
});
Given("its first assignment was {int} minutes ago", function (age) {
    this.data().timeline[this.lastIssue][0].created_at = this.ago(age);
});
When("Copilot is reassigned {int} minutes ago", function (age) {
    this.data().timeline[this.lastIssue].push({ event: "assigned", assignee: bot, created_at: this.ago(age) });
});
When("PR {int} dropped {string} {int} minutes ago", function (number, prefix, age) {
    const pr = this.data().pulls.find(p => p.number === number);
    const original = pr.title;
    assert.ok(original.startsWith(prefix));
    pr.title = original.slice(prefix.length).trim();
    this.data().timeline[number] = [{ event: "renamed", created_at: this.ago(age), rename: { from: original, to: pr.title } }];
});
Given("its workflow runs need approval", function () {
    const pr = this.lastPull.row;
    this.data().runs.push({ head_branch: pr.head.ref, created_at: this.ago(5), pull_requests: [{ number: pr.number }] });
});
Then("PR {int} links to {string}", async function (number, url) {
    assert.equal(await this.page.locator("#active").getByRole("link", { name: `#${number}` }).getAttribute("href"), url);
});
Then("there is no PR link in the active sessions table", async function () {
    assert.equal(await this.page.locator("#active tbody td:nth-child(4) a").count(), 0);
});
When("I follow the session's {string} link", async function (label) {
    await this.page.locator("#active").getByRole("link", { name: label }).first().click();
});
Then("the targeted Needs row shows {string} for PR {int}", async function (label, pr) {
    const row = this.page.locator("#needs-data tbody tr:target");
    await row.getByText(label, { exact: true }).waitFor();
    assert.match(await row.getByRole("link").getAttribute("href"), new RegExp(`/pull/${pr}$`));
});
Then("the summary shows {string}", async function (expected) {
    await this.page.locator("#summary strong").first().waitFor();
    const cards = await this.page.locator("#summary > div").evaluateAll(nodes =>
        nodes.map(n => `${n.querySelector("strong").textContent} ${n.querySelector("span").textContent}`));
    assert.deepEqual(cards, list(expected));
});

// ---- local sessions ------------------------------------------------------------------------------------------

Given("local ticket {int} {string} is queued for a local worker", function (n, ticket) {
    this.localIssue(n, ticket, ["afs:worker:local"], [["afs:worker:local", 3]]);
});
Given("local ticket {int} {string} was claimed by {string} {int} minutes ago with its lease renewed {int} minutes ago",
    function (n, ticket, worker, claimed, renewed) {
        const current = this.lease(worker, 30 - renewed);
        this.localIssue(n, ticket, ["afs:worker:local", "afs:claimed", current],
            [["afs:worker:local", claimed + 2], ["afs:claimed", claimed], [this.lease(worker, 30 - claimed), claimed],
                [current, renewed]]);
    });
Given("local ticket {int} {string} was claimed by {string} {int} minutes ago and its lease ran out", function (n, ticket, worker, claimed) {
    const stale = this.lease(worker, -5);
    this.localIssue(n, ticket, ["afs:worker:local", "afs:claimed", stale], [["afs:claimed", claimed], [stale, 35]]);
});
Given("local ticket {int} {string} was claimed by {string} {int} minutes ago and delivered PR {int} {int} minutes ago",
    function (n, ticket, worker, claimed, pr, delivered) {
        this.localIssue(n, ticket, ["afs:worker:local", "afs:delivered"],
            [["afs:claimed", claimed], [this.lease(worker, 30 - claimed), claimed], ["afs:delivered", delivered]]);
        const row = this.pull(cloudRepo, pr, { title: `${ticket}: holds`, branch: `local/${ticket}`, age: delivered + 5 });
        this.data().timeline[n].push({ event: "cross-referenced", source: { issue: {
            number: pr, pull_request: {}, repository_url: `https://api.github.com/repos/martins-vds/${cloudRepo}` } } });
        this.data().pr_commits[pr] = [{ sha: "abc1234def", html_url: github(cloudRepo, "commit/abc1234def"),
            commit: { message: `${ticket}: migrate holds\n\ndetails`, committer: { date: this.ago(delivered + 6) } } }];
        this.lastLocal = { ...this.lastLocal, pr: row };
    });
Given("its PR adds a session record with {float} credits, {int} output tokens and these tool calls:", function (credits, output, calls) {
    const { pr } = this.lastLocal;
    const name = `.migration/costs/${pr.number}-s.json`;
    this.data().files[pr.number] = [{ filename: name, status: "added" }, { filename: "src/holds/views.py", status: "modified" }];
    const activity = calls.hashes().map(c => ({ at: this.ago(Number(c.minutes)), tool: c.tool, ...(c.detail ? { detail: c.detail } : {}) }));
    const counts = {};
    for (const a of activity) counts[a.tool] = (counts[a.tool] ?? 0) + 1;
    this.data().contents[`${pr.head.sha}:${name}`] = JSON.stringify({ ended_at: this.ago(20), models: { "gpt-6-luna": { output } },
        usage_checkpoint: { credits, premium_requests: 3 }, activity, tool_counts: counts });
});
Given("the target's billing check verified today's credits", function () {
    const day = new Date(this.now - 20 * 60_000).toISOString().slice(0, 10);
    this.data().contents["HEAD:.migration/costs/billing/verdicts.json"] = JSON.stringify({ days: { [day]: { verified: true } } });
});
When("I select the timeline bar for {string}", async function (ticket) {
    await this.page.locator(`#timeline-chart a[aria-label^="${ticket} ·"]`).click();
});
When("I open the details of {string}", async function (ticket) {
    await this.page.locator("#sessions tbody tr").filter({ hasText: ticket }).getByRole("link", { name: "Details" }).click();
});
Then("the timeline has lanes {string}", async function (names) {
    await this.page.locator("#timeline-chart .lane").first().waitFor();
    assert.deepEqual(await this.page.locator("#timeline-chart .lane").allTextContents(), list(names));
});
Then("the session details show {string}", async function (text) {
    await this.page.locator("#detail-body").getByText(text, { exact: false }).first().waitFor({ timeout: 5000 });
});
async function events(page) {
    await page.locator("#detail-body .events li").first().waitFor();
    return page.locator("#detail-body .events li").evaluateAll(nodes =>
        nodes.map(li => [...li.childNodes].filter(n => n.nodeName !== "TIME").map(n => n.textContent).join("").trim()));
}
Then("the session's events are {string}", async function (texts) {
    assert.deepEqual(await events(this.page), list(texts));
});
Then("the session's events start with {string}", async function (texts) {
    const actual = await events(this.page);
    const expected = list(texts);
    assert.equal(actual.length, expected.length, JSON.stringify(actual));
    expected.forEach((text, i) => assert.ok(actual[i].startsWith(text), `${actual[i]} should start with ${text}`));
});
When("I group costs by {string}", async function (by) {
    await this.page.locator("#cost-group").selectOption(by);
});

// ---- freshness and read-only -----------------------------------------------------------------------------------

Given("the runner is signed in to the GitHub CLI", function () {
    assert.ok(this.env.GH_TOKEN);
});
When("I generate {string} and {string}", async function (one, two) {
    for (const name of [one, two]) await this.generate(name);
});
Then("the GitHub reads used the runner's credentials", async function () {
    const log = await this.requestLog();
    for (const repo of repos) {
        assert.ok(log.some(record => record.endpoint.startsWith(`repos/martins-vds/${repo}/issues?`)));
        assert.ok(log.some(record => record.endpoint.startsWith(`repos/martins-vds/${repo}/pulls?`)));
    }
    assert.ok(log.every(record => record.authenticated && record.method === "GET"));
});
When("the runner cannot read {string}", function (repo) { this.fixture.denied = repo; });
Then("{string} and {string} generation fail with that repository's gh error", async function (one, two) {
    for (const name of [one, two]) {
        await assert.rejects(this.generate(name), error =>
            error.stderr.includes(`repos/martins-vds/${this.fixture.denied}/`) && error.stderr.includes("gh: Not Found (HTTP 404)"));
    }
});
Given("all datasets were generated {int} minutes ago", async function (minutes) {
    await this.generatedTimes(minutes);
});
Then("every dataset shows its Generated time and no stale datasets", async function () {
    const times = this.page.locator(".meta time");
    assert.deepEqual(await times.evaluateAll(nodes => nodes.map(n => n.dateTime)), Array(snapshotFiles.length).fill(this.ago(4)));
    assert.equal(await this.page.getByText("Stale", { exact: true }).count(), 0);
});
Then("only {string} is stale", async function (names) {
    await this.page.locator("#sessions-meta").getByText("Stale", { exact: true }).waitFor();
    const ids = await this.page.getByText("Stale", { exact: true }).evaluateAll(nodes =>
        nodes.map(n => n.closest("[id]").id.replace(/-meta$/, "")));
    assert.deepEqual(ids, list(names));
});
When("I open the {string} generator details", async function (name) {
    this.details = this.page.locator(`#${name}-meta details`);
    await this.details.locator("summary").click();
});
Then("the details show the generator source and the command that actually ran", async function () {
    assert.equal(await this.details.getAttribute("open"), "");
    const [source, command] = await this.details.locator("pre").allTextContents();
    assert.match(source, /def needs\(repos\):/);
    assert.equal(command, this.commands.needs);
});
Then("the canvas has no GitHub write controls or endpoints", async function () {
    assert.equal(await this.page.locator("form, [role=button]").count(), 0);
    assert.deepEqual(await this.page.locator("button").allTextContents(), ["Refresh now"]);
    const links = await this.page.locator("tbody a, #timeline-chart a").evaluateAll(nodes => nodes.map(a => a.getAttribute("href")));
    assert.ok(links.length);
    assert.ok(links.every(url => url.startsWith("#") || new URL(url).origin === "https://github.com"));
    assert.ok(this.network.every(r => r.method === "GET" && r.url.startsWith(this.server.url)));
    const writes = await this.page.request.post(`${this.server.url}data`, { data: { human_check: "passed" } });
    assert.equal(writes.status(), 404);
    const crossSiteRefresh = await this.page.request.post(`${this.server.url}refresh`, {
        headers: { origin: "https://example.com", "sec-fetch-site": "cross-site" },
    });
    assert.equal(crossSiteRefresh.status(), 404);
});
