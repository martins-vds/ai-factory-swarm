import { CanvasError, createCanvas, joinSession } from "@microsoft/copilot-sdk/extension";
import manifest from "./extension.json" with { type: "json" };
import { startServer } from "./server.mjs";

const servers = new Map();
const [declaration] = manifest.canvases;
const actionHandlers = {
    async dataset_status({ instanceId }) {
        const entry = servers.get(instanceId);
        if (!entry) throw new CanvasError("not_open", "The dashboard is not open.");
        return (await entry).status();
    },
};

await joinSession({
    canvases: { definitions: [createCanvas({
        ...declaration,
        actions: declaration.actions.map(action => ({ ...action, handler: actionHandlers[action.name] })),
        async open({ instanceId }) {
            if (!servers.has(instanceId)) servers.set(instanceId, startServer());
            try {
                return { title: "Operator dashboard", url: (await servers.get(instanceId)).url };
            } catch (error) {
                servers.delete(instanceId);
                throw error;
            }
        },
        async onClose({ instanceId }) {
            const entry = servers.get(instanceId);
            servers.delete(instanceId);
            if (entry) (await entry).server.close();
        },
    })] },
});
