import { bindings, defineConfig, triggers } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
	worker: {
		name: "praxis-recorder",
		compatibilityDate: "2026-12-23",
		entrypoint,
		observability: { enabled: true, traces: { enabled: true } },
		// No public address: the Worker only runs on its schedule, and its copies are private.
		workersDev: false,
		previewUrls: false,
		env: {
			COPIES: bindings.kv(),
		},
		// 12:00 UTC (17:30 IST) is after both issuers have published and before New York opens.
		// 16:00 UTC (21:30 IST) runs again only if the first copy was incomplete or out of date,
		// and is still before the 15:30 New York decision time.
		triggers: [triggers.scheduled({ schedule: "0 12,16 * * MON-SAT" })],
	},
});
