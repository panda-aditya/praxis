import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
	worker: {
		name: "praxis-recorder",
		compatibilityDate: "2026-12-23",
		entrypoint,
		observability: { enabled: true, traces: { enabled: true } },
		// No public address: it could only run on a schedule, and its copies are private.
		workersDev: false,
		previewUrls: false,
		env: {
			COPIES: bindings.kv(),
		},
		// Off since 23 December 2026, when the study ended. While it ran, the schedule was
		// "0 12,16 * * MON-SAT": 12:00 UTC (17:30 IST) is after both issuers have published and
		// before New York opens, and 16:00 UTC (21:30 IST) retried an incomplete first copy.
		// An empty list here does not remove a schedule already set: that was cleared through the API.
		triggers: [],
	},
});
