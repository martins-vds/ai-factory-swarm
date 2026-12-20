import {
    WARNINGS, ageMinutes, approvalKey, classify, costTotals, lanes, safeGitHubUrl, sessionKey, splitSessions, waited, whereLabel,
} from "./model.mjs";

const $ = id => document.getElementById(id);
let data;
let now;
const state = (text, warning = false) => el("span", text, warning ? "pill warning" : "pill");

function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
}

function link(text, url, external = true) {
    const href = external ? safeGitHubUrl(url) : url;
    if (!href) return el("span", text);
    const a = el("a", text);
    a.href = href;
    if (external) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
    }
    return a;
}

function table(container, headers, rows, empty) {
    if (!rows.length) {
        container.replaceChildren(el("p", empty, "empty"));
        return;
    }
    const wrap = el("div", null, "table-wrap");
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", headers.join(", "));
    const t = el("table");
    const head = t.createTHead().insertRow();
    for (const label of headers) {
        const th = el("th", label);
        th.scope = "col";
        head.append(th);
    }
    const body = t.createTBody();
    for (const { cells, id } of rows) {
        const row = body.insertRow();
        if (id) row.id = id;
        for (const cell of cells) row.insertCell().append(cell ?? "—");
    }
    wrap.append(t);
    container.replaceChildren(wrap);
}

function renderMeta(name) {
    const container = $(`${name}-meta`);
    const { doc, source, error, pending, snapshotError } = data[name];
    const meta = el("div", null, "meta");
    const generated = doc?.meta.find(m => m.label === "Generated")?.value;
    if (generated) {
        const time = el("time", new Date(generated).toLocaleString());
        time.dateTime = generated;
        const info = el("span", "Generated ");
        info.append(time, ` · ${source}`);
        meta.append(info);
        if (ageMinutes(generated, now) > (name === "sessions" ? 5 : 60)) meta.append(state("Stale", true));
    }
    if (pending) meta.append(el("span", "Refreshing via gh…"));
    if (doc) {
        const details = el("details");
        details.open = container.querySelector("details")?.open ?? false;
        details.append(el("summary", "Generator & input"));
        for (const item of doc.meta.filter(m => m.label !== "Generated")) {
            details.append(el("strong", item.label), el("pre", item.value));
        }
        meta.append(details);
    }
    for (const problem of [error, snapshotError].filter(Boolean)) meta.append(el("span", problem, "error"));
    container.replaceChildren(meta);
}

const rowsOf = name => data[name].doc?.rows ?? [];
const waitingFor = name => data[name].pending ? "Waiting for GitHub data…" : "No dataset available.";
const repo = row => row.repo.split("/").at(-1);
const target = row => `need-${approvalKey(row)}`;
const minutes = value => `${Math.max(0, Math.floor(value))} min`;
const clock = value => new Date(value).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const credits = value => `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })} credits ($${(value / 100).toFixed(2)})`;

function showNeeds(active) {
    const needs = new Map(rowsOf("needs").map(row => [approvalKey(row), row]));
    for (const row of active) {
        if (!row.approval) continue;
        const key = approvalKey(row.approval);
        const legacyKey = [...needs].find(([, need]) => need.kind === row.approval.kind &&
            need.repo === row.repo && (need.number === row.pr || need.title === row.approval.title))?.[0];
        if (legacyKey && legacyKey !== key) needs.delete(legacyKey);
        const mark = data.sessions.doc.meta.find(m => m.label === "Generated").value;
        if (!needs.has(key)) needs.set(key, { ...row.approval, sessionGenerated: mark });
    }
    const rows = [...needs.values()].sort((a, b) => Date.parse(a.waiting_since) - Date.parse(b.waiting_since));
    table($("needs-data"), ["Kind", "Repository", "Item", "Waiting"], rows.map(row => {
        const item = el("span");
        item.append(link(row.title, row.url));
        if (row.sessionGenerated) item.append(el("small", `From sessions · ${new Date(row.sessionGenerated).toLocaleString()}`));
        return { id: target(row), cells: [row.kind, `${repo(row)}${row.number ? ` #${row.number}` : ""}`,
            item, waited(row.waiting_since, now)] };
    }), data.needs.doc ? "Nothing waits on the operator." : waitingFor("needs"));
}

function costCell(row) {
    if (!row.cost) return row.status === "finished" ? el("span", "no record", "muted") : null;
    if (row.cost.credits == null) return el("span", `${row.cost.output_tokens.toLocaleString()} output tokens`);
    const cell = el("span", credits(row.cost.credits));
    cell.append(el("small", row.cost.verified ? "verified" : "unverified"));
    return cell;
}

function sessionRows(rows, finished) {
    return rows.map(row => {
        const status = classify(row, now);
        const end = finished ? Date.parse(row.finished_at) : now;
        const interval = row.status === "queued" ? NaN : ageMinutes(row.started_at, end);
        const limit = row.kind === "cloud" && !finished ? " of 60" : "";
        const statusCell = el("span");
        statusCell.append(state(status, WARNINGS.has(status)));
        if (row.approval) {
            const note = el("small");
            note.append(link("Runs need approval", `#${encodeURIComponent(target(row.approval))}`, false));
            statusCell.append(note);
        }
        const cells = [whereLabel(row), repo(row),
            link(`#${row.issue}`, `https://github.com/${row.repo}/issues/${row.issue}`),
            row.pr ? link(`#${row.pr}`, row.url) : null, row.ticket, row.agent,
            Number.isFinite(interval) ? `${minutes(interval)}${limit}` : "—", statusCell];
        if (finished) cells.push(costCell(row));
        cells.push(link("Details", `#${sessionKey(row)}`, false));
        return { cells, id: `row-${sessionKey(row)}` };
    });
}

function showSessions(active, finished) {
    const statuses = active.map(row => classify(row, now));
    const totals = [
        ["Running in the cloud", active.filter(r => r.kind === "cloud" && r.status !== "starting").length],
        ["Running locally", active.filter(r => r.kind === "local" && r.status !== "queued").length],
        ["Queued for a local worker", active.filter(r => r.status === "queued").length],
        ["Need a look", statuses.filter(s => WARNINGS.has(s)).length],
    ];
    $("summary").replaceChildren(...totals.map(([key, n]) => {
        const card = el("div");
        card.append(el("strong", data.sessions.doc ? n : "—"), el("span", key));
        return card;
    }));
    const headers = ["Where", "Repository", "Issue", "PR", "Ticket", "Agent"];
    table($("active"), [...headers, "Elapsed", "Status", "Details"], sessionRows(active, false),
        data.sessions.doc ? "No sessions are running." : waitingFor("sessions"));
    table($("finished"), [...headers, "Duration", "Status", "Cost", "Details"], sessionRows(finished, true),
        data.sessions.doc ? "No sessions finished in the last 7 days." : waitingFor("sessions"));
}

const svgNS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, text) {
    const node = document.createElementNS(svgNS, tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    if (text != null) node.textContent = text;
    return node;
}

function showTimeline(rows) {
    const host = $("timeline-chart");
    const groups = lanes(rows, now);
    if (!groups.length) {
        host.replaceChildren(el("p", data.sessions.doc ? "No sessions in the last 24 hours." : waitingFor("sessions"), "empty"));
        return;
    }
    const left = 150, right = 36, track = 26, pad = 8, top = 24;
    const width = Math.max(640, host.clientWidth || 900);
    const tracksOf = bars => Math.max(...bars.map(b => b.track)) + 1;
    const laneTop = [];
    let y0 = top;
    for (const [, bars] of groups) { laneTop.push(y0); y0 += tracksOf(bars) * track + pad; }
    const height = y0 + 4;
    const from = now - 24 * 3_600_000;
    const x = t => left + (t - from) / (now - from) * (width - left - right);
    const svg = svgEl("svg", { width, height, role: "group", "aria-label": "Sessions in the last 24 hours, by where they ran" });
    for (let h = 0; h <= 24; h += 3) {
        const t = from + h * 3_600_000;
        svg.append(svgEl("line", { x1: x(t), x2: x(t), y1: top - 6, y2: height - 4, class: "grid" }),
            svgEl("text", { x: x(t), y: 12, class: "axis", "text-anchor": "middle" },
                h === 24 ? "now" : new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })));
    }
    const selected = decodeURIComponent(location.hash.slice(1));
    groups.forEach(([lane, bars], i) => {
        const y = laneTop[i];
        if (i) svg.append(svgEl("line", { x1: 0, x2: width, y1: y - pad / 2, y2: y - pad / 2, class: "lane-rule" }));
        svg.append(svgEl("text", { x: 4, y: y + track / 2 + 4, class: "lane" }, lane));
        for (const { row, start, end, track: t } of bars) {
            const by = y + t * track;
            const status = classify(row, now);
            const label = `${row.ticket ?? `#${row.issue}`} · ${row.agent ?? "agent"} · ${whereLabel(row)} · ${status} · ` +
                `${clock(row.started_at)}${row.finished_at ? ` → ${clock(row.finished_at)}` : " → now"}`;
            const a = svgEl("a", { href: `#${sessionKey(row)}`, "aria-label": label,
                class: `bar-link${selected === sessionKey(row) ? " selected" : ""}` });
            const w = Math.max(4, x(end) - x(start));
            a.append(svgEl("title", {}, label),
                svgEl("rect", { x: x(start), y: by + 3, width: w, height: track - 6, rx: 4,
                    class: `bar ${status.replace(/\s+/g, "-")}` }));
            if (w > 60) a.append(svgEl("text", { x: x(start) + 6, y: by + track / 2 + 4, class: "bar-text" }, row.ticket ?? `#${row.issue}`));
            svg.append(a);
        }
    });
    const chart = el("div", null, "chart");
    chart.append(svg);
    host.replaceChildren(chart);
}

function showDetail(rows) {
    const body = $("detail-body");
    const key = decodeURIComponent(location.hash.slice(1));
    const row = key.startsWith("session-") ? rows.find(r => sessionKey(r) === key) : null;
    if (!row) {
        if (!body.querySelector(".empty")) body.replaceChildren(el("p", "Select a session in the tables or the timeline.", "empty"));
        return;
    }
    const status = classify(row, now);
    const head = el("dl", null, "facts");
    for (const [label, value] of [
        ["Ticket", row.ticket ?? "—"], ["Agent", row.agent ?? "—"], ["Where", whereLabel(row)], ["Status", status],
        ["Started", row.started_at ? clock(row.started_at) : "—"], ["Ended", row.finished_at ? clock(row.finished_at) : "—"],
        ...(row.lease_expires_at ? [["Lease until", clock(row.lease_expires_at)]] : []),
    ]) head.append(el("dt", label), el("dd", value));
    const refs = el("dd");
    refs.append(link(`${repo(row)} #${row.issue}`, `https://github.com/${row.repo}/issues/${row.issue}`));
    if (row.pr) refs.append(" · ", link(`PR #${row.pr}`, row.url));
    head.append(el("dt", "Links"), refs);
    if (row.cost) {
        const c = row.cost;
        head.append(el("dt", "Cost"), el("dd", [
            c.credits == null ? "credits unknown (no usage checkpoint)" : `${credits(c.credits)} · ${c.verified ? "verified" : "unverified"}`,
            `${c.output_tokens.toLocaleString()} output tokens`,
            c.premium_requests ? `${c.premium_requests} premium requests` : null,
            c.models.length ? c.models.join(", ") : null,
        ].filter(Boolean).join(" · ")));
    }
    const events = el("div");
    events.append(el("h3", "What happened"));
    if (row.events?.length) {
        const list = el("ol", null, "events");
        for (const e of row.events) {
            const item = el("li", null, `event ${e.kind}`);
            const time = el("time", clock(e.at));
            time.dateTime = e.at;
            item.append(time, " ", e.url ? link(e.text, e.url) : e.text);
            list.append(item);
        }
        events.append(list);
    } else {
        events.append(el("p", row.status === "queued" ? "Waiting for a local worker to claim it." : "No events recorded yet.", "empty"));
    }
    const activity = el("div");
    activity.append(el("h3", "What it ran"));
    if (row.activity?.length) {
        const counts = Object.entries(row.tool_counts ?? {}).map(([tool, n]) => `${tool} ${n}`).join(" · ");
        if (counts) activity.append(el("p", counts, "note"));
        const grid = el("div");
        table(grid, ["Time", "Tool", "Detail"], row.activity.map(a => ({ cells: [a.at ? clock(a.at) : "—", a.tool, a.detail ?? "—"] })), "");
        activity.append(grid);
    } else {
        activity.append(el("p", row.status === "finished"
            ? "No tool activity in this session's record."
            : "Tool activity arrives with the session's record, when it finishes.", "empty"));
    }
    body.replaceChildren(head, events, activity);
}

function showCosts(finished) {
    const by = $("cost-group").value;
    const rows = costTotals(finished, by);
    const heading = { day: "Day", agent: "Agent", ticket: "Ticket", where: "Where" }[by];
    const fmt = n => n ? n.toLocaleString(undefined, { maximumFractionDigits: 2 }) : "0";
    table($("costs-data"), [heading, "Sessions", "Verified credits", "Unverified credits", "Without credits", "Output tokens", "USD (all credits)"],
        rows.map(g => ({ cells: [g.key, String(g.sessions), fmt(g.verified), fmt(g.unverified), String(g.unpriced),
            g.output.toLocaleString(), `$${((g.verified + g.unverified) / 100).toFixed(2)}`] })),
        data.sessions.doc ? "No finished sessions in the last 7 days." : waitingFor("sessions"));
}

const allSessions = () => rowsOf("sessions");
function render() {
    for (const name of Object.keys(data)) renderMeta(name);
    const rows = allSessions();
    const { active, finished } = splitSessions(rows, now);
    showNeeds(active);
    showSessions(active, finished);
    showTimeline(rows);
    showDetail(rows);
    showCosts(finished);
}

let lastPayload;
async function loadData() {
    try {
        if (!document.hidden || !data) {
            const path = $("refresh-schedule").value === "default" ? "data" : "data?passive=1";
            const response = await fetch(path, { signal: AbortSignal.timeout(10_000) });
            if (!response.ok) throw new Error(`Local data request returned ${response.status}`);
            const payload = await response.text();
            now = Date.now();
            if (payload !== lastPayload) {
                const next = JSON.parse(payload);
                for (const name of Object.keys(next)) {
                    if (JSON.stringify(next[name].doc) === JSON.stringify(data?.[name]?.doc)) next[name].doc = data[name].doc;
                }
                data = next;
                lastPayload = payload;
                render();
            } else if (document.activeElement?.closest("#sessions, #needs, #detail") == null) {
                render();
            }
            $("connection").textContent = "";
        }
    } catch (error) {
        $("connection").textContent = `Dashboard data unavailable: ${error.message}`;
    }
}

async function poll() {
    await loadData();
    setTimeout(poll, 15_000);
}

async function refresh() {
    try {
        const response = await fetch("refresh", { method: "POST", signal: AbortSignal.timeout(10_000) });
        if (!response.ok) throw new Error(`Local refresh request returned ${response.status}`);
        await loadData();
    } catch (error) {
        $("connection").textContent = `Dashboard refresh unavailable: ${error.message}`;
    }
}

let refreshTimer;
function scheduleRefresh() {
    clearTimeout(refreshTimer);
    const interval = $("refresh-interval");
    const custom = $("refresh-schedule").value === "interval";
    const invalid = !interval.validity.valid || !interval.value;
    $("interval-control").hidden = !custom;
    $("interval-error").hidden = !custom || !invalid;
    interval.setAttribute("aria-invalid", String(custom && invalid));
    if (!custom || invalid) return;
    refreshTimer = setTimeout(() => {
        if (!document.hidden) refresh();
        scheduleRefresh();
    }, Number(interval.value) * 60_000);
}

window.addEventListener("hashchange", () => {
    if (!data) return;
    showTimeline(allSessions());
    showDetail(allSessions());
});
$("cost-group").addEventListener("change", () => { if (data) showCosts(splitSessions(allSessions(), now).finished); });
$("refresh-now").addEventListener("click", () => { refresh(); scheduleRefresh(); });
$("refresh-schedule").addEventListener("change", scheduleRefresh);
$("refresh-interval").addEventListener("input", scheduleRefresh);
poll();
