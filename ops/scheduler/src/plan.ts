// Which workflows to start, and when.
//
// GitHub's own schedules for these workflows are unreliable on this repository: most
// scheduled times never fire. This Worker runs every 15 minutes during each job's window
// and starts the workflow through workflow_dispatch when no run of it has been created
// since 00:00 UTC that day. A run of any kind counts, including a failed one: a failed
// trade run needs a person to look at it and rerun with --acknowledge, so it is never
// retried automatically. GitHub's schedules stay in place as extra backups; the trade job
// stops at once, sending nothing, when the session's batch is already finished.

export interface Job {
	workflow: string;
	/** First minute of the window, minutes after 00:00 UTC. */
	from: number;
	/** End of the window (exclusive), minutes after 00:00 UTC. */
	until: number;
	/** workflow_dispatch inputs, all strings. */
	inputs: Record<string, string>;
}

export const JOBS: readonly Job[] = [
	// The daily paper-trading run, after each New York session. dry_run "false" matches a
	// scheduled run: the workflow still sends nothing unless the repository variable
	// PRAXIS_LIVE is "true". The window ends well before the 14:30 UTC open (13:30 in
	// New York summer time).
	{ workflow: "trade.yml", from: 1 * 60 + 30, until: 6 * 60, inputs: { dry_run: "false" } },
	// The shadow books, after the opening auction prices for the session are published.
	{ workflow: "shadow.yml", from: 5 * 60 + 30, until: 12 * 60, inputs: {} },
];

/** Tuesday to Saturday in UTC: the mornings after Monday to Friday New York sessions. */
export function isRunDay(now: Date): boolean {
	const day = now.getUTCDay(); // 0 = Sunday
	return day >= 2 && day <= 6;
}

export function dueJobs(now: Date, jobs: readonly Job[] = JOBS): Job[] {
	if (!isRunDay(now)) return [];
	const minute = now.getUTCHours() * 60 + now.getUTCMinutes();
	return jobs.filter((j) => minute >= j.from && minute < j.until);
}

/** YYYY-MM-DD of the UTC date, for GitHub's `created` filter. */
export function utcDate(now: Date): string {
	return now.toISOString().slice(0, 10);
}
