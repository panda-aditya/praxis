"""SQLite schema for the point-in-time store.

Every row records ``available_at``: the UTC time it became knowable. Reads filter on it,
so a backtest can ask "what was known at time T?" without seeing later information.

- ``bars``: raw (unadjusted) daily OHLCV. Knowable at the session's close.
- ``corporate_actions``: splits and cash dividends. Knowable from the open of the ex-date,
  which is when they first change prices; the source gives no declaration date, so this is
  the earliest time Praxis treats them as known.
- ``sec_filings``: each 10-K and 10-Q, with EDGAR's acceptance time and the SIC code from its
  header. Usable from the first session close after acceptance
  (``praxis.calendar.first_close_after``).
- ``opening_auctions``: each session's opening-auction price (the largest opening print,
  the listing exchange's auction), which is what an opening order fills at. Knowable at the
  open.
- ``bar_revisions``: when the vendor revises a stored bar, the version it replaces, with
  when it was replaced. Reads use the current version, which is what a replay of the
  past sees too: research treats the vendor's latest data as known at each close (a
  stated limitation); the earlier versions are there to audit what changed.
- ``sec_facts``: XBRL facts, each carrying its filing's ``available_at``. A restated value
  arrives in a later filing as a new row; the original is kept.
- ``results_releases``: each 8-K reporting results of operations (Item 2.02), with EDGAR's
  acceptance time. Usable from the first session close after acceptance.
- ``auction_revisions``: when a stored opening-auction price is replaced by a different
  one, the version it replaces, with when it was replaced (as ``bar_revisions``).
- ``action_changes``: when a write changes or removes stored corporate actions, the rows it
  replaced (``old``) and the ids it added alongside (``added``), under one change number,
  so the actions held at any earlier time can be rebuilt. A write that only adds records
  nothing: a new action is taken as known from its own ``available_at``, as a new bar is.
- ``fund_days``: every version of each fund's NAV, shares and assets at a close, rebuilt from
  the saved copies of the fund files. ``available_at`` is the fetch that first showed it, or
  the next session's open (an assumption) for rows already in the first saved copy.
- ``fund_reports``: a fund's net assets from Form N-PORT, usable from EDGAR's acceptance.
- ``closing_auctions``: each session's largest closing-auction print, the official close.
- ``spread_samples``: bid-ask spreads just after 15:31 on sampled days, for the cost estimates.

Minute bars are too many for this file and live in ``praxis.market.minutes``.

The ``sec_*`` and ``results_releases`` tables belong to the first version. They stay because
migrations are never edited, and dropping them would empty an archived store opened here.

Times are stored as ISO 8601 text in UTC (``YYYY-MM-DDTHH:MM:SS+00:00``) and dates as
``YYYY-MM-DD``, so text comparison orders them correctly. Migrations apply in order and
are tracked with SQLite's ``user_version``, as in Lumina.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

MIGRATIONS: tuple[str, ...] = (
    # 1: prices and corporate actions
    """
    CREATE TABLE bars (
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        open          REAL NOT NULL,
        high          REAL NOT NULL,
        low           REAL NOT NULL,
        close         REAL NOT NULL,
        volume        REAL NOT NULL,
        vwap          REAL,
        trade_count   INTEGER,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        PRIMARY KEY (symbol, session)
    ) WITHOUT ROWID;

    CREATE TABLE corporate_actions (
        id            TEXT PRIMARY KEY,
        symbol        TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('split', 'cash_dividend')),
        ex_date       TEXT NOT NULL,
        ratio         REAL,
        cash          REAL,
        record_date   TEXT,
        payable_date  TEXT,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        CHECK ((kind = 'split' AND ratio IS NOT NULL AND ratio > 0 AND cash IS NULL)
            OR (kind = 'cash_dividend' AND cash IS NOT NULL AND cash >= 0 AND ratio IS NULL))
    );
    CREATE INDEX corporate_actions_by_symbol ON corporate_actions (symbol, ex_date);
    """,
    # 2: SEC filings and XBRL facts
    """
    CREATE TABLE sec_filings (
        accn          TEXT PRIMARY KEY,
        cik           TEXT NOT NULL,
        form          TEXT NOT NULL,
        filed         TEXT NOT NULL,
        report_date   TEXT,
        accepted_at   TEXT NOT NULL,
        acceptance_source TEXT NOT NULL CHECK (acceptance_source IN ('edgar', 'filed_date')),
        available_at  TEXT NOT NULL,
        sic           INTEGER,
        ingested_at   TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE INDEX sec_filings_by_cik ON sec_filings (cik, available_at);

    CREATE TABLE sec_facts (
        cik           TEXT NOT NULL,
        namespace     TEXT NOT NULL,
        tag           TEXT NOT NULL,
        unit          TEXT NOT NULL,
        start         TEXT NOT NULL DEFAULT '',
        end           TEXT NOT NULL,
        val           REAL NOT NULL,
        fy            INTEGER,
        fp            TEXT,
        form          TEXT NOT NULL,
        filed         TEXT NOT NULL,
        accn          TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        PRIMARY KEY (cik, namespace, tag, unit, start, end, accn)
    ) WITHOUT ROWID;
    CREATE INDEX sec_facts_by_available ON sec_facts (cik, available_at);
    """,
    # 3: opening-auction prices, and every earlier version of a revised bar
    """
    CREATE TABLE opening_auctions (
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        price         REAL NOT NULL CHECK (price > 0),
        size          REAL NOT NULL,
        exchange      TEXT NOT NULL,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        PRIMARY KEY (symbol, session)
    ) WITHOUT ROWID;

    CREATE TABLE bar_revisions (
        revision      INTEGER PRIMARY KEY,  -- order of replacement
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        open          REAL NOT NULL,
        high          REAL NOT NULL,
        low           REAL NOT NULL,
        close         REAL NOT NULL,
        volume        REAL NOT NULL,
        vwap          REAL,
        trade_count   INTEGER,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        replaced_at   TEXT NOT NULL
    );
    CREATE INDEX bar_revisions_by_bar ON bar_revisions (symbol, session);
    """,
    # 4: drop bars with no trades. The vendor carries a retired ticker's last price
    # forward as zero-volume bars until the ticker is reused; they are not prices.
    """
    DELETE FROM bars WHERE volume <= 0 AND (trade_count IS NULL OR trade_count = 0);
    """,
    # 5: 8-K results releases (Item 2.02), for the earnings-event sleeve
    """
    CREATE TABLE results_releases (
        accn          TEXT PRIMARY KEY,
        cik           TEXT NOT NULL,
        form          TEXT NOT NULL,
        filed         TEXT NOT NULL,
        items         TEXT NOT NULL,
        accepted_at   TEXT NOT NULL,
        acceptance_source TEXT NOT NULL CHECK (acceptance_source IN ('edgar', 'filed_date')),
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE INDEX results_releases_by_cik ON results_releases (cik, available_at);
    """,
    # 6: earlier versions of opening-auction prices and corporate actions
    """
    CREATE TABLE auction_revisions (
        revision      INTEGER PRIMARY KEY,  -- order of replacement
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        price         REAL NOT NULL,
        size          REAL NOT NULL,
        exchange      TEXT NOT NULL,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        replaced_at   TEXT NOT NULL
    );
    CREATE INDEX auction_revisions_by_auction ON auction_revisions (symbol, session);

    CREATE TABLE action_changes (
        change        INTEGER NOT NULL,
        role          TEXT NOT NULL CHECK (role IN ('old', 'added')),
        id            TEXT NOT NULL,
        symbol        TEXT NOT NULL,
        kind          TEXT,
        ex_date       TEXT,
        ratio         REAL,
        cash          REAL,
        record_date   TEXT,
        payable_date  TEXT,
        source        TEXT,
        available_at  TEXT,
        replaced_at   TEXT NOT NULL,
        PRIMARY KEY (change, role, id)
    ) WITHOUT ROWID;
    CREATE INDEX action_changes_by_symbol ON action_changes (symbol);
    """,
    # 7: fund sizes at each close, and net assets from Form N-PORT
    """
    CREATE TABLE fund_days (
        ticker        TEXT NOT NULL,
        session       TEXT NOT NULL,
        version       INTEGER NOT NULL,     -- 1 is the first; a correction adds the next
        nav           REAL NOT NULL CHECK (nav > 0),
        shares        REAL NOT NULL CHECK (shares > 0),
        assets        REAL NOT NULL CHECK (assets > 0),
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        availability_source TEXT NOT NULL CHECK (availability_source IN ('observed', 'assumed')),
        seen_at       TEXT NOT NULL,        -- when the first copy showing it was fetched
        PRIMARY KEY (ticker, session, version)
    ) WITHOUT ROWID;

    CREATE TABLE fund_reports (
        accession     TEXT PRIMARY KEY,
        ticker        TEXT NOT NULL,
        series_id     TEXT NOT NULL,
        form          TEXT NOT NULL,
        report_date   TEXT NOT NULL,
        net_assets    REAL NOT NULL CHECK (net_assets > 0),
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE INDEX fund_reports_by_ticker ON fund_reports (ticker, available_at);
    """,
    # 8: closing auctions, and spreads measured from quotes on sampled days
    """
    CREATE TABLE closing_auctions (
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        price         REAL NOT NULL CHECK (price > 0),
        size          REAL NOT NULL CHECK (size > 0),
        exchange      TEXT NOT NULL,
        source        TEXT NOT NULL,
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        PRIMARY KEY (symbol, session)
    ) WITHOUT ROWID;

    CREATE TABLE spread_samples (
        symbol        TEXT NOT NULL,
        session       TEXT NOT NULL,
        quotes        INTEGER NOT NULL,
        spread_bp     REAL NOT NULL,        -- time-weighted over the first ten seconds
        mid           REAL NOT NULL CHECK (mid > 0),  -- at the start
        available_at  TEXT NOT NULL,
        ingested_at   TEXT NOT NULL,
        PRIMARY KEY (symbol, session)
    ) WITHOUT ROWID;
    """,
)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) a store and bring its schema up to date."""
    conn = sqlite3.connect(str(path), timeout=60)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version > len(MIGRATIONS):
        raise RuntimeError(f"store schema {version} is newer than this code ({len(MIGRATIONS)})")
    for i in range(version, len(MIGRATIONS)):
        # One transaction per migration, so a failure leaves the previous version intact.
        try:
            conn.executescript(f"BEGIN;\n{MIGRATIONS[i]}\nPRAGMA user_version = {i + 1};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
