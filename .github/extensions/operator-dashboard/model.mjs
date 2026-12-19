export const FINISHED_MINUTES = 7 * 1440;
export const TIMELINE_MINUTES = 1440;

export function ageMinutes(value, now) {
    return (now - Date.parse(value)) / 60_000;
}

export function classify(row, now) {
    if (row.status === "finished") return row.outcome === "handoff" ? "handed off" : row.outcome ?? "finished";
    if (row.kind === "local") {
        if (row.status === "queued") return "queued";
        if (row.status === "lapsed") return "lease lapsed";
        return row.lease_expires_at && Date.parse(row.lease_expires_at) < now ? "lease expired" : "running";
    }
    const elapsed = ageMinutes(row.started_at, now);
    if (row.status === "starting") return elapsed >= 15 ? "no PR" : "starting";
    if (elapsed > 60 && ageMinutes(row.last_commit_at ?? row.started_at, now) >= 10) return "over limit";
    if (elapsed >= 50) return "near limit";
    return "running";
}

export const WARNINGS = new Set(["no PR", "near limit", "over limit", "lease expired", "lease lapsed", "handed off"]);

export function splitSessions(rows, now) {
    return {
        active: rows.filter(row => row.status !== "finished"),
        finished: rows.filter(row => row.status === "finished" && ageMinutes(row.finished_at, now) <= FINISHED_MINUTES)
            .sort((a, b) => Date.parse(b.finished_at) - Date.parse(a.finished_at)),
    };
}

export function sessionKey(row) {
    return `session-${row.repo.replace(/[^A-Za-z0-9]+/g, "-")}-${row.issue}-${Date.parse(row.started_at)}`;
}

export function whereLabel(row) {
    return row.where === "cloud" ? "Cloud" : row.where === "local" ? "Local (not claimed)" : row.where;
}

/** Timeline lanes: sessions overlapping [now - span, now], the cloud first, then workers by name. */
export function lanes(rows, now, span = TIMELINE_MINUTES) {
    const from = now - span * 60_000;
    const out = new Map();
    for (const row of rows) {
        if (row.status === "queued" || !row.started_at) continue;
        const start = Date.parse(row.started_at);
        const end = row.finished_at ? Date.parse(row.finished_at) : now;
        if (end < from || start > now) continue;
        const lane = whereLabel(row);
        if (!out.has(lane)) out.set(lane, []);
        out.get(lane).push({ row, start: Math.max(start, from), end: Math.min(end, now) });
    }
    // Overlapping sessions in one lane (a worker runs several at once) get their own track.
    for (const bars of out.values()) {
        const ends = [];
        bars.sort((a, b) => a.start - b.start);
        for (const bar of bars) {
            bar.track = ends.findIndex(end => end <= bar.start);
            if (bar.track < 0) bar.track = ends.length;
            ends[bar.track] = bar.end;
        }
    }
    return [...out].sort(([a], [b]) => (a === "Cloud" ? -1 : b === "Cloud" ? 1 : a.localeCompare(b)));
}

/** How long something has waited: hours under a day, days after. */
export function waited(since, now) {
    const minutes = Math.max(0, ageMinutes(since, now));
    return minutes < 1440 ? `${(minutes / 60).toFixed(1)} h` : `${(minutes / 1440).toFixed(1)} d`;
}

/** Finished sessions' cost, totalled by day, agent, ticket or where. Unpriced sessions are counted, not guessed. */
export function costTotals(rows, by) {
    const key = row => by === "day" ? row.finished_at.slice(0, 10) : by === "where" ? whereLabel(row) : row[by] ?? "—";
    const groups = new Map();
    for (const row of rows) {
        const k = key(row);
        const g = groups.get(k) ?? { key: k, sessions: 0, verified: 0, unverified: 0, unpriced: 0, output: 0 };
        g.sessions += 1;
        const cost = row.cost;
        if (cost?.credits == null) g.unpriced += 1;
        else if (cost.verified) g.verified += cost.credits;
        else g.unverified += cost.credits;
        g.output += cost?.output_tokens ?? 0;
        groups.set(k, g);
    }
    return [...groups.values()].sort((a, b) => by === "day" ? b.key.localeCompare(a.key) : a.key.localeCompare(b.key));
}

export function approvalKey(row) {
    return row.branch ? `${row.repo}:${row.branch}` : row.id;
}

export function safeGitHubUrl(value) {
    try {
        const url = new URL(value);
        return url.origin === "https://github.com" && !url.username && !url.password ? url.href : null;
    } catch {
        return null;
    }
}
