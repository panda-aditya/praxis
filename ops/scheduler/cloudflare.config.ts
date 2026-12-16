import { bindings, defineConfig, triggers } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
	worker: {
		name: "praxis-scheduler",
		compatibilityDate: "2026-12-08",
		entrypoint,
		observability: { enabled: true },
		// No public address: the Worker only runs on its schedule.
		workersDev: false,
		previewUrls: false,
		env: {
			// A fine-grained GitHub token for this repository only, with Actions read and write.
			GITHUB_TOKEN: bindings.secret(),
		},
		// Every 15 minutes, 01:00 to 11:45 UTC, Tuesday to Saturday; src/plan.ts decides
		// which workflows are due.
		triggers: [triggers.scheduled({ schedule: "*/15 1-11 * * TUE-SAT" })],
	},
});
