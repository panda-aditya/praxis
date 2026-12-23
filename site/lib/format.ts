// Figures as the page prints them: signed basis points, dollars, dates in words.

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
