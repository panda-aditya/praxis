/**
 * components/Site.tsx
 *
 * The pieces shared with adityapanda.dev: the mark, the header whose mark and name lead home, with
 * "/ Praxis" saying where you are, the section pills and the code; the switch
 * between the two versions; numbered section headings; the footer.
 */

export const SITE_URL = "https://adityapanda.dev";
export const REPO_URL = "https://github.com/panda-aditya/praxis";
export const BLOB = `${REPO_URL}/blob/main`;
export const FULCRUM_URL = "https://fulcrum.adityapanda.dev/";

/** The two studies, newest first: what each is called and where its page is. */
export const VERSIONS = [
  { id: "v2", path: "/", name: "Leveraged ETFs", note: "current" },
  { id: "v1", path: "/v1/", name: "Factor portfolio", note: "ended" },
] as const;
export type Version = (typeof VERSIONS)[number]["id"];

/** Each page's sections, for the header. */
const SECTIONS: Record<Version, [string, string][]> = {
  v2: [["flow", "Forced trade"], ["result", "Result"], ["limits", "Limits"], ["method", "Method"], ["tried", "Registry"]],
  v1: [["live", "Live"], ["backtest", "Backtest"], ["exposures", "Exposures"], ["factors", "Factors"], ["orderbooks", "Order books"], ["method", "Method"]],
}; // fmt: skip

/**
 * A link to the site's other page, as an ordinary page load. The framework's own link swaps the page in place and
 * then scrolls to its first part that isn't sticky, which on these pages left the reader at the footer.
 */
export function PageLink({ to, ...rest }: { to: string } & Omit<React.ComponentProps<"a">, "href">) {
  return <a href={`${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}${to}`} {...rest} />;
}

/** The choice of which study to view, at the top of both pages. */
export function VersionSwitch({ version }: { version: Version }) {
  return (
    <nav aria-label="Version" className="mb-10 flex flex-wrap items-center gap-2" data-testid="versions">
      {VERSIONS.map((v) => (
        <PageLink key={v.id} to={v.path} className="pill min-h-11 gap-2 px-4" aria-current={v.id === version ? "page" : undefined}>
          <b className="font-medium">{v.id}</b> {v.name}
          <span className="opacity-60">{v.note}</span>
        </PageLink>
      ))}
    </nav>
  );
}

export function Mark() {
  return (
    <span className="mark" aria-hidden="true">
      {Array.from({ length: 9 }, (_, k) => (
        <i key={k} />
      ))}
    </span>
  );
}

export function SiteHeader({ version }: { version: Version }) {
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
          {SECTIONS[version].map(([id, label]) => (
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

/** A numbered section heading: "01 The forced trade" */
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
          Historical research only; no real money is traded. Not investment advice. Code under the MIT licence.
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
