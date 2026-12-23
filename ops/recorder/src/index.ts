// Copies the ProShares and Direxion fund files once a day.
//
// Direxion's files are replaced every day, so a day not copied is lost. Dated copies of
// ProShares' files show when each day's assets were published and whether they changed.
// Each run is one KV entry named by its start time; jobs/record_funds.py brings them home.

import { env } from "cloudflare:workers";
import { expected, FILES, PROSHARES_BYTES, type Source, url, wholeRows } from "./files.ts";

const TRIES = 2; // 31 files must stay within the 50 requests one run may make
const RETRY_BUDGET = 15;

export interface SavedFile {
	source: Source;
	ticker: string;
	fetchedAt: string;
	/** The server's own time for the file; empty if it gave none. */
	lastModified: string;
	/** True if only the newest rows were asked for. */
	partial: boolean;
	text: string;
}

export interface Run {
	files: SavedFile[];
	problems: string[];
}

export interface RunInfo {
	complete: boolean;
	files: number;
	problems: number;
}

class Budget {
	constructor(private left: number) {}
	take(): boolean {
		return this.left-- > 0;
	}
}

async function copy(source: Source, ticker: string, budget: Budget): Promise<SavedFile> {
	const partial = source === "proshares";
	const headers: Record<string, string> = { "User-Agent": "Praxis-Research" };
	if (partial) headers.Range = `bytes=0-${PROSHARES_BYTES - 1}`;
	let problem = "";
	for (let attempt = 1; attempt <= TRIES; attempt++) {
		if (attempt > 1 && !budget.take()) break;
		try {
			const res = await fetch(url(source, ticker), {
				headers,
				signal: AbortSignal.timeout(20_000),
				cf: { cacheTtl: 0 },
			});
			const want = partial ? 206 : 200;
			if (res.status === want) {
				const text = await res.text();
				const stamp = res.headers.get("Last-Modified");
				return {
					source,
					ticker,
					// After the body arrived: by this time the file was certainly public.
					fetchedAt: new Date().toISOString(),
					lastModified: stamp ? new Date(stamp).toISOString() : "",
					partial,
					text: partial ? wholeRows(text) : text,
				};
			}
			await res.body?.cancel();
			problem = `HTTP ${res.status}`;
		} catch (e) {
			problem = e instanceof Error ? e.message : String(e);
		}
	}
	throw new Error(`${ticker}: ${problem}`);
}

export async function record(now: Date): Promise<Run> {
	const budget = new Budget(RETRY_BUDGET);
	const wanted = (Object.keys(FILES) as Source[]).flatMap((source) =>
		FILES[source].map((ticker) => ({ source, ticker })),
	);
	const results = await Promise.allSettled(
		wanted.map(({ source, ticker }) => copy(source, ticker, budget)),
	);
	const run: Run = { files: [], problems: [] };
	for (const result of results) {
		if (result.status === "rejected") {
			run.problems.push((result.reason as Error).message);
			continue;
		}
		const file = result.value;
		run.files.push(file);
		const want = expected(file.source, now);
		if (want !== undefined && !file.text.includes(want)) {
			run.problems.push(`${file.ticker}: not updated yet`);
		}
	}
	return run;
}

/** Saves today's copy, unless a complete one is already saved. Returns its key. */
export async function tick(now: Date): Promise<string | undefined> {
	const saved = await env.COPIES.list<RunInfo>({ prefix: now.toISOString().slice(0, 10) });
	if (saved.keys.some((k) => k.metadata?.complete)) return undefined;
	const run = await record(now);
	const info: RunInfo = {
		complete: run.problems.length === 0,
		files: run.files.length,
		problems: run.problems.length,
	};
	const key = now.toISOString();
	await env.COPIES.put(key, JSON.stringify(run), { metadata: info });
	console.log(JSON.stringify({ key, ...info, details: run.problems }));
	return key;
}

export default {
	fetch(): Response {
		return new Response("Not found", { status: 404 });
	},
	async scheduled(controller: ScheduledController): Promise<void> {
		await tick(new Date(controller.scheduledTime));
	},
} satisfies ExportedHandler;
