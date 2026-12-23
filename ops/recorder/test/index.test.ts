import { env } from "cloudflare:workers";
import { afterEach, beforeEach, expect, it, vi } from "vite-plus/test";
import { expected, wholeRows } from "../src/files.ts";
import { type Run, type RunInfo, tick } from "../src/index.ts";

const NOON = new Date("2026-12-23T12:00:00Z"); // a Wednesday
const RETRY = new Date("2026-12-23T16:00:00Z");
const PRO = "Date,NAV\n12/22/2026,54\n12/21/2026,53\n12/18/20";
const DX = '"TradeDate"\n"12/23/2026 12:00:00 AM","SPXL"';

let calls: Request[] = [];
let answer: (req: Request, call: number) => Response;

const normal = (req: Request): Response =>
	req.url.includes("profunds")
		? new Response(PRO, {
				status: 206,
				headers: { "Last-Modified": "Wed, 23 Dec 2026 02:50:49 GMT" },
			})
		: new Response(DX);

beforeEach(async () => {
	calls = [];
	answer = normal;
	vi.stubGlobal("fetch", async (input: RequestInfo, init?: RequestInit) => {
		const req = new Request(input, init);
		calls.push(req);
		return answer(req, calls.filter((c) => c.url === req.url).length);
	});
	for (const k of (await env.COPIES.list()).keys) await env.COPIES.delete(k.name);
});
afterEach(() => vi.unstubAllGlobals());

async function saved(): Promise<{ key: string; info: RunInfo; run: Run }[]> {
	const { keys } = await env.COPIES.list<RunInfo>();
	return Promise.all(
		keys.map(async (k) => ({
			key: k.name,
			info: k.metadata as RunInfo,
			run: (await env.COPIES.get<Run>(k.name, "json")) as Run,
		})),
	);
}

it("saves every file once, and does nothing on the second run", async () => {
	await tick(NOON);
	expect(await tick(RETRY)).toBeUndefined();
	const [only, ...rest] = await saved();
	expect(rest).toEqual([]);
	expect(only?.key).toBe("2026-12-23T12:00:00.000Z");
	expect(only?.info).toEqual({ complete: true, files: 31, problems: 0 });
	expect(calls).toHaveLength(31);
	const tqqq = only?.run.files.find((f) => f.ticker === "TQQQ");
	expect(tqqq).toMatchObject({ partial: true, lastModified: "2026-12-23T02:50:49.000Z" });
	expect(tqqq?.text).toBe("Date,NAV\n12/22/2026,54\n12/21/2026,53\n");
	const spxl = only?.run.files.find((f) => f.ticker === "SPXL");
	expect(spxl).toMatchObject({ partial: false, lastModified: "", text: DX });
});

it("asks ProShares for the newest rows only, and Direxion for the whole file", async () => {
	await tick(NOON);
	const range = (part: string) => calls.find((c) => c.url.includes(part))?.headers.get("Range");
	expect(range("TQQQ")).toBe("bytes=0-16383");
	expect(range("SPXL")).toBeNull();
});

it("saves the other files when one fails, and copies again later", async () => {
	answer = (req) => (req.url.includes("SOXL") ? new Response("no", { status: 503 }) : normal(req));
	await tick(NOON);
	answer = normal;
	await tick(RETRY);
	const [first, second] = await saved();
	expect(first?.info).toEqual({ complete: false, files: 30, problems: 1 });
	expect(first?.run.problems).toEqual(["SOXL: HTTP 503"]);
	expect(second?.info.complete).toBe(true);
});

it("tries a failed request once more", async () => {
	answer = (req, call) => (call === 1 ? new Response("no", { status: 500 }) : normal(req));
	await tick(NOON);
	// 31 first tries and 15 retries: never more than the 50 requests a run may make.
	expect(calls).toHaveLength(46);
	expect((await saved())[0]?.info.files).toBe(15);
});

it("keeps a file that is out of date, and copies again later", async () => {
	answer = (req) =>
		req.url.includes("SPXL") ? new Response(DX.replace("12/23", "12/22")) : normal(req);
	await tick(NOON);
	const [first] = await saved();
	expect(first?.info).toEqual({ complete: false, files: 31, problems: 1 });
	expect(first?.run.problems).toEqual(["SPXL: not updated yet"]);
});

it("knows which date each file should show", () => {
	expect(expected("proshares", new Date("2026-12-21T12:00:00Z"))).toBe("\n12/18/2026,"); // Monday
	expect(expected("proshares", new Date("2026-12-26T12:00:00Z"))).toBe("\n12/25/2026,"); // Saturday
	expect(expected("direxion", new Date("2026-12-21T12:00:00Z"))).toBe('"12/21/2026 ');
	expect(expected("direxion", new Date("2026-12-26T12:00:00Z"))).toBeUndefined();
});

it("drops a row cut part-way", () => {
	expect(wholeRows("a\nb\nc")).toBe("a\nb\n");
	expect(wholeRows("a\n")).toBe("a\n");
});
