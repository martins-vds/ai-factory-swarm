import { execFile } from "node:child_process";
import { copyFile, mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const root = fileURLToPath(new URL("../../", import.meta.url));
const fakeGh = fileURLToPath(new URL("fake-gh.py", import.meta.url));
const exec = promisify(execFile);
export const repos = ["ai-factory-pilot-target", "ai-factory-synthetic-target", "ai-factory-swarm"];
export const cloudRepo = "ai-factory-synthetic-target";
export const base = "main";
export const bot = { login: "Copilot" };
export const snapshotFiles = ["needs.json", "sessions.json"];
export const list = text => text.split(/,\s*/);
export const github = (repo, path) => `https://github.com/martins-vds/${repo}/${path}`;

export class DashboardWorld {
    async init() {
        this.dir = await mkdtemp(join(tmpdir(), "afs-dashboard-bdd-"));
        this.now = Math.floor(Date.now() / 1000) * 1000;
        this.fixture = { repos: {} };
        this.snapshots = join(this.dir, "snapshots");
        this.bin = join(this.dir, "bin");
        await Promise.all([this.snapshots, this.bin].map(path => mkdir(path, { recursive: true })));
        await copyFile(fakeGh, join(this.bin, "gh"));
        this.env = {
            PATH: `${this.bin}:${process.env.PATH}`,
            GH_TOKEN: "bdd-viewer-credential",
            DASHBOARD_GH_FIXTURE: join(this.dir, "github.json"),
            DASHBOARD_GH_LOG: join(this.dir, "github.log"),
        };
        this.commands = {};
        this.network = [];
    }

    ago(minutes) { return new Date(this.now - minutes * 60_000).toISOString(); }
    data(repo = cloudRepo) {
        return this.fixture.repos[repo] ??= { pulls: [], issues: [], labelled: [], runs: [], files: {}, contents: {},
            timeline: {}, commits: {}, pr_commits: {} };
    }

    pull(repo, n, { title = `PR #${n}`, draft = false, age = 30, branch = `copilot/pr-${n}`, author = { login: "viewer" }, baseRef = "main" } = {}) {
        const row = { number: n, title, draft, state: "open", html_url: github(repo, `pull/${n}`), user: author,
            created_at: this.ago(age), updated_at: this.ago(0), head: { ref: branch, sha: `sha${n}` }, base: { ref: baseRef } };
        this.data(repo).pulls.push(row);
        this.data(repo).commits[row.head.sha] = this.ago(30);
        this.lastPull = { repo, row };
        return row;
    }

    /** A ticket for local workers: labels now, and its timeline of labelled events (name, minutes ago). */
    localIssue(n, ticket, labels, events = [], repo = cloudRepo) {
        const row = { number: n, state: "open", title: `Migrate ${ticket}`, created_at: this.ago(600), updated_at: this.ago(0),
            body: `**Ticket:** \`${ticket}\`. **Role:** \`afs-migrator\`. **Base branch:** \`main\`.`,
            html_url: github(repo, `issues/${n}`), labels: labels.map(name => ({ name })) };
        this.data(repo).labelled.push(row);
        this.data(repo).timeline[n] = events.map(([name, age]) => ({ event: "labeled", label: { name }, created_at: this.ago(age) }));
        this.lastLocal = { repo, n, ticket };
        return row;
    }

    lease(worker, minutesFromNow) {
        const t = new Date(this.now + minutesFromNow * 60_000);
        const p = v => String(v).padStart(2, "0");
        return `afs:lease:${worker}:${t.getUTCFullYear()}${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}T${p(t.getUTCHours())}${p(t.getUTCMinutes())}Z`;
    }

    issue(n, age, pr) {
        this.data().issues.push({ number: n, state: "open", assignees: [bot], updated_at: this.ago(0),
            title: "Migrate LL-02", body: "**Role:** `afs-migrator`", labels: [], html_url: github(cloudRepo, `issues/${n}`) });
        this.data().timeline[n] = [{ event: "assigned", assignee: bot, created_at: this.ago(age) }];
        if (pr) this.data().timeline[n].push({ event: "cross-referenced", source: { issue: {
            ...pr, repository_url: `https://api.github.com/repos/martins-vds/${cloudRepo}`, pull_request: {},
        } } });
        this.lastIssue = n;
    }

    async writeFixture() {
        await writeFile(this.env.DASHBOARD_GH_FIXTURE, JSON.stringify(this.fixture));
    }

    async generate(dataset) {
        await this.writeFixture();
        const out = join(this.snapshots, `${dataset}.json`);
        const args = repos.flatMap(repo => ["--repo", `martins-vds/${repo}`]);
        const argv = [dataset, ...args, "--out", out];
        this.commands[dataset] = ["tools/afs-dashboard", ...argv].join(" ");
        await exec("python3", ["tools/afs-dashboard", ...argv], { cwd: root, env: { ...process.env, ...this.env } });
    }

    async generatedTimes(minutes) {
        for (const name of snapshotFiles) {
            const file = join(this.snapshots, name);
            let doc = { rows: [], meta: [{ label: "Generated" }] };
            if (this.generatedAll) doc = JSON.parse(await readFile(file, "utf8"));
            doc.meta.find(item => item.label === "Generated").value = this.ago(minutes);
            await writeFile(file, JSON.stringify(doc));
        }
        this.generatedAll = true;
    }

    async requestLog() {
        return (await readFile(this.env.DASHBOARD_GH_LOG, "utf8")).trim().split("\n").map(line => JSON.parse(line));
    }
}
