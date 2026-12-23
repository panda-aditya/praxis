// The files to copy each day, and what makes a day's copy complete.
//
// The list must match praxis/funds/leverage.csv; tests/test_funds.py checks that it does.

export type Source = "proshares" | "direxion";

export const FILES: Record<Source, readonly string[]> = {
	proshares: [
		"DDM",
		"DOG",
		"DXD",
		"MVV",
		"MYY",
		"MZZ",
		"PSQ",
		"QID",
		"QLD",
		"RWM",
		"SDOW",
		"SDS",
		"SH",
		"SMDD",
		"SPXU",
		"SQQQ",
		"SRTY",
		"SSO",
		"TQQQ",
		"TWM",
		"UDOW",
		"UMDD",
		"UPRO",
		"URTY",
		"UWM",
	],
	direxion: ["SOXL", "SOXS", "SPXL", "SPXS", "TNA", "TZA"],
};

/** ProShares' files hold every day since launch, newest first. This much is about 9 months. */
export const PROSHARES_BYTES = 16 * 1024;

export function url(source: Source, ticker: string): string {
	return source === "proshares"
		? `https://accounts.profunds.com/etfdata/ByFund/${ticker}-historical_nav.csv`
		: `https://www.direxion.com/holdings/${ticker}.csv`;
}

/** The text up to its last line break, so that a file cut part-way has only whole rows. */
export function wholeRows(text: string): string {
	return text.slice(0, text.lastIndexOf("\n") + 1);
}

/** MM/DD/YYYY, as both issuers write dates. */
function usDate(day: Date): string {
	const [year, month, date] = day.toISOString().slice(0, 10).split("-");
	return `${month}/${date}/${year}`;
}

/** What a file must contain to be up to date at `now`. A holiday makes this wrong, which
 * costs one unneeded second copy. */
export function expected(source: Source, now: Date): string | undefined {
	const day = new Date(now);
	if (source === "direxion") {
		return day.getUTCDay() === 6 ? undefined : `"${usDate(day)} `;
	}
	do day.setUTCDate(day.getUTCDate() - 1);
	while (day.getUTCDay() === 0 || day.getUTCDay() === 6);
	return `\n${usDate(day)},`;
}
