import { env } from "cloudflare:workers";
import { dueJobs, type Job, utcDate } from "./plan.ts";

const REPO = "panda-aditya/praxis";
const API = `https://api.github.com/repos/${REPO}/actions/workflows`;

function headers(): HeadersInit {
	return {
		Accept: "application/vnd.github+json",
		Authorization: `Bearer ${env.GITHUB_TOKEN}`,
		"User-Agent": "praxis-scheduler",
		"X-GitHub-Api-Version": "2022-11-28",
	};
}

/** Number of runs of the workflow created since 00:00 UTC today, of any event or status. */
async function runsToday(job: Job, now: Date): Promise<number> {
	const query = new URLSearchParams({ created: `>=${utcDate(now)}`, per_page: "1" });
	const url = `${API}/${job.workflow}/runs?${query}`;
	const res = await fetch(url, { headers: headers() });
	if (!res.ok) throw new Error(`${job.workflow}: listing runs failed with ${res.status}`);
	const body = (await res.json()) as { total_count: number };
	return body.total_count;
}

async function dispatch(job: Job): Promise<void> {
	const res = await fetch(`${API}/${job.workflow}/dispatches`, {
		method: "POST",
		headers: headers(),
		body: JSON.stringify({ ref: "main", inputs: job.inputs }),
	});
	if (res.status !== 204) throw new Error(`${job.workflow}: dispatch failed with ${res.status}`);
}

export async function tick(now: Date): Promise<string[]> {
	const log: string[] = [];
	for (const job of dueJobs(now)) {
		const count = await runsToday(job, now);
		if (count > 0) {
			log.push(`${job.workflow}: ${count} run(s) today, nothing to do`);
			continue;
		}
		await dispatch(job);
		log.push(`${job.workflow}: no run today, started one`);
	}
	return log;
}

export default {
	fetch(): Response {
		return new Response("Not found", { status: 404 });
	},
	async scheduled(controller: ScheduledController): Promise<void> {
		for (const line of await tick(new Date(controller.scheduledTime))) console.log(line);
	},
} satisfies ExportedHandler;
