import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";
import manifest from "./extension.json" with { type: "json" };

const stub = `data:text/javascript,${encodeURIComponent(`
export class CanvasError extends Error {
    constructor(code, message) { super(message); this.code = code; }
}
export function createCanvas(options) { return options; }
export async function joinSession(options) { globalThis.dashboardRegistration = options; }
`)}`;
const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
        if (specifier === "@microsoft/copilot-sdk/extension") return { url: stub, shortCircuit: true };
        return nextResolve(specifier, context);
    },
});
await import("./extension.mjs");
hooks.deregister();
const registration = globalThis.dashboardRegistration;
delete globalThis.dashboardRegistration;

test("manifest declaration and registered canvas stay in sync", () => {
    assert.equal(manifest.version, 1);
    assert.equal(manifest.initialization, "module");
    const [canvas] = registration.canvases.definitions;
    const { open, onClose, actions, ...declaration } = canvas;
    assert.deepEqual({ ...declaration, actions: actions.map(({ handler, ...action }) => action) }, manifest.canvases[0]);
    assert.equal(typeof open, "function");
    assert.equal(typeof onClose, "function");
    assert.ok(actions.every(action => typeof action.handler === "function"));
});

test("opening, querying and closing a canvas instance", async t => {
    const [canvas] = registration.canvases.definitions;
    const [action] = canvas.actions;
    const context = { instanceId: "dashboard-test" };
    await assert.rejects(action.handler(context), { code: "not_open" });
    const opened = await canvas.open(context);
    t.after(() => canvas.onClose(context));
    assert.equal((await canvas.open(context)).url, opened.url);
    assert.equal((await fetch(opened.url)).status, 200);
    const status = await action.handler(context);
    assert.deepEqual(Object.keys(status).sort(), ["needs", "sessions"]);
    await canvas.onClose(context);
    await assert.rejects(action.handler(context), { code: "not_open" });
});
