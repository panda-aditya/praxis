// Figures as the pages print them: signed basis points and percentages, dollars, dates in words.

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

/** A signed plain number with a real minus: 0.4213 -> "+0.42". One that rounds to zero has no sign. */
export function num(x: number, digits = 2): string {
  const s = Math.abs(x).toFixed(digits);
  if (Number(s) === 0) return s;
  return `${x < 0 ? "−" : "+"}${s}`;
}

/** Basis points: 0.351 -> "+0.35 bp". */
export const bp = (x: number, digits = 2) => `${num(x, digits)} bp`;

/** Millions of dollars in words: 2494.7 -> "$2.49 billion", 74.5 -> "$75 million". */
export function money(musd: number): string {
  const m = Math.abs(musd);
  if (m >= 999.5) return `$${(m / 1000).toFixed(2)} billion`;
  if (m >= 9.95) return `$${Math.round(m)} million`;
  return `$${m.toFixed(1)} million`;
}

/** "2026-12-14" -> "14 December 2026". */
export function day(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

/** 0.0123 -> "+1.23%" (signed unless `signed` is false); one that rounds to zero has no sign. */
export function pct(x: number, digits = 2, signed = true): string {
  const s = Math.abs(x * 100).toFixed(digits);
  if (Number(s) === 0) return `${s}%`;
  return `${signed ? (x > 0 ? "+" : "−") : ""}${s}%`;
}

/** 1234.5 -> "$1,235"; negative amounts use a minus sign. */
export function usd(x: number, digits = 0): string {
  const s = Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${x < 0 ? "−" : ""}$${s}`;
}

/** A factor's id as words: "gross_profitability" -> "Gross profitability". */
export function factorName(id: string): string {
  const s = id.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
