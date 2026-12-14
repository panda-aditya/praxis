/**
 * components/Site.tsx
 *
 * The pieces shared with adityapanda.dev: the mark, the header whose mark and name lead home, with
 * "/ Praxis" saying where you are, the section pills and the code; numbered section headings; the footer.
 */

export const SITE_URL = "https://adityapanda.dev";
export const REPO_URL = "https://github.com/panda-aditya/praxis";
export const BLOB = `${REPO_URL}/blob/main`;
export const FULCRUM_URL = "https://fulcrum.adityapanda.dev/";

export const SECTIONS = [
  ["live", "Live"],
  ["changes", "Changes"],
  ["backtest", "Backtest"],
  ["exposures", "Exposures"],
  ["factors", "Factors"],
  ["method", "Method"],
] as const;

export function Mark() {
  return (
    <span className="mark" aria-hidden="true">
      {Array.from({ length: 9 }, (_, k) => (
        <i key={k} />
      ))}
    </span>
  );
}

export function SiteHeader() {
  return (
    <header className="sticky top-0 z-30 border-b border-border bg-canvas/85 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-x-6 gap-y-2 px-[var(--pad)] py-3">
        <div className="flex items-center gap-3">
          <a href={SITE_URL} className="flex min-h-11 items-center gap-3 no-underline" aria-label="Aditya Panda, home">
            <Mark />
            <b className="text-base font-semibold tracking-[-0.01em]">Aditya Panda</b>
          </a>
          <span className="font-data text-xs uppercase tracking-[0.08em] text-muted">/ Praxis</span>
        </div>
        <nav aria-label="Sections" className="order-3 flex w-full gap-1.5 overflow-x-auto lg:order-none lg:w-auto">
          {SECTIONS.map(([id, label]) => (
            <a key={id} href={`#${id}`} className="pill shrink-0">
              {label}
            </a>
          ))}
        </nav>
        <nav aria-label="Elsewhere" className="flex items-center gap-2">
          <a
            href={REPO_URL}
            className="pill min-h-11 px-4 text-ink"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Praxis on GitHub (opens in a new tab)"
          >
            GitHub ↗
          </a>
        </nav>
      </div>
    </header>
  );
}

/** A numbered section heading: "01 Live record" */
export function SectionHead({ n, title, children }: { n: string; title: string; children?: React.ReactNode }) {
  return (
    <>
      <h2 className="doc-h">
        <i>{n}</i>
        {title}
      </h2>
      {children && <p className="prose-mute mt-4 max-w-[66ch]">{children}</p>}
    </>
  );
}

export function Stat({ value, label }: { value: string; label: string }) {
  return (
    <div className="stat">
      <b className="font-data">{value}</b>
      <span>{label}</span>
    </div>
  );
}

export function Footer() {
  return (
    <footer className="border-t border-border">
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-4 px-[var(--pad)] py-8 text-sm text-muted">
        <p>
          Paper trading and historical simulation only. Not investment advice. Code under the MIT licence.
        </p>
        <nav aria-label="More" className="flex flex-wrap gap-4">
          <a className="hl" href={REPO_URL} target="_blank" rel="noopener noreferrer">
            Code
          </a>
          <a className="hl" href={FULCRUM_URL}>
            Fulcrum
          </a>
          <a className="hl" href={SITE_URL}>
            adityapanda.dev
          </a>
        </nav>
      </div>
    </footer>
  );
}
