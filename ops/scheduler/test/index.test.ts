import { expect, it } from "vite-plus/test";
import { dueJobs, isRunDay, JOBS, utcDate } from "../src/plan.ts";

const at = (iso: string) => new Date(iso);
const names = (iso: string) => dueJobs(at(iso)).map((j) => j.workflow);

it("runs only on the mornings after New York sessions", () => {
	expect(isRunDay(at("2026-12-15T02:00:00Z"))).toBe(true); // Tuesday
	expect(isRunDay(at("2026-12-19T02:00:00Z"))).toBe(true); // Saturday
	expect(isRunDay(at("2026-12-20T02:00:00Z"))).toBe(false); // Sunday
	expect(isRunDay(at("2026-12-21T02:00:00Z"))).toBe(false); // Monday
});

it("starts the trade job from 01:30 UTC and stops offering it at 06:00", () => {
	expect(names("2026-12-16T01:15:00Z")).toEqual([]);
	expect(names("2026-12-16T01:30:00Z")).toEqual(["trade.yml"]);
	expect(names("2026-12-16T05:45:00Z")).toEqual(["trade.yml", "shadow.yml"]);
	expect(names("2026-12-16T06:00:00Z")).toEqual(["shadow.yml"]);
});

it("offers the shadow job from 05:30 to before 12:00 UTC", () => {
	expect(names("2026-12-16T05:15:00Z")).toEqual(["trade.yml"]);
	expect(names("2026-12-16T11:45:00Z")).toEqual(["shadow.yml"]);
	expect(names("2026-12-16T12:00:00Z")).toEqual([]);
});

it("sends a live-eligible trade run, still gated by PRAXIS_LIVE in the workflow", () => {
	expect(JOBS.find((j) => j.workflow === "trade.yml")?.inputs).toEqual({ dry_run: "false" });
});

it("uses the UTC date for the runs-today check", () => {
	expect(utcDate(at("2026-12-16T01:30:00Z"))).toBe("2026-12-16");
});
