"""Daily bars and corporate actions from Alpaca's market data API.

Bars are requested unadjusted (``adjustment=raw``); Praxis adjusts on read. They are also
requested with ``asof=-``, which turns off the API's symbol mapping: by default a ticker is
read as the security that holds it today, so the history of a ticker that later passed to
another company (or a member's ticker that was later reused) comes back as the wrong
security's prices. With mapping off, each date gives what traded under that ticker then.

Corporate actions are splits, cash dividends and spin-offs. A spin-off is recorded as a cash
distribution: the value of the new company's shares that one parent share receives, at the new
company's opening price on the ex-date (the same moment the action becomes known), which is
what selling the distributed shares at that open would raise. A spin-off whose new company
has no bar on the ex-date is not recorded and is listed in ``skipped``. The API can return
one dividend once per security that ever used the ticker; repeats of the same payment (same
amount, type and dates) are kept once, while genuinely separate payments on one ex-date (a
regular and a variable dividend) are both kept.

A daily bar is
stamped at midnight New York time and becomes knowable at that session's close. Corporate
actions become knowable at the open of their ex-date (the API gives no declaration date).

HTTP goes through an injectable ``fetch`` function, so tests run without the network.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock
from typing import Any

from praxis import calendar, holdout
from praxis.config import AlpacaKeys
from praxis.store.prices import Bar, CorporateAction, OpeningAuction
from praxis.timeutil import require_utc, utc_now

DATA_URL = "https://data.alpaca.markets"
NEW_YORK = calendar.NEW_YORK
Fetch = Callable[[str, dict[str, str]], dict[str, Any]]


class AlpacaError(RuntimeError):
    pass


def http_fetch(keys: AlpacaKeys, *, retries: int = 5, pause: float = 1.0) -> Fetch:
    """A fetch function that signs requests and retries rate limits, server errors and
    dropped connections. A request that reaches into the closed holdout is never sent."""
    headers = {
        "APCA-API-KEY-ID": keys.key_id,
        "APCA-API-SECRET-KEY": keys.secret,
        "Accept": "application/json",
    }

    def fetch(path: str, params: dict[str, str]) -> dict[str, Any]:
        holdout.check_request(path, params)
        url = f"{DATA_URL}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    body: dict[str, Any] = json.load(resp)
                    return body
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                    wait = float(e.headers.get("Retry-After") or pause * 2**attempt)
                    time.sleep(min(wait, 60.0))
                    continue
                # The body may explain the error; it never contains our keys.
                detail = e.read().decode("utf-8", "replace")[:300]
                raise AlpacaError(f"HTTP {e.code} for {path}: {detail}") from None
            except (OSError, http.client.HTTPException) as e:
                if attempt < retries:
                    time.sleep(pause * 2**attempt)
                    continue
                raise AlpacaError(f"network error for {path}: {e!r}") from None
        raise AlpacaError(f"gave up on {path}")  # pragma: no cover

    return fetch


# The free market-data plan refuses SIP data from the last 15 minutes.
RECENT_DATA_DELAY = timedelta(minutes=20)


def end_param(end: date, now: datetime) -> str:
    """The request's end time: the end of ``end`` in New York, but never later than
    ``RECENT_DATA_DELAY`` before ``now``. A bare date would mean the end of that day, which
    can still be ahead of the current time."""
    day_end = datetime.combine(end, clock(23, 59, 59), NEW_YORK).astimezone(UTC)
    t = min(day_end, require_utc(now) - RECENT_DATA_DELAY)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class AlpacaData:
    def __init__(self, fetch: Fetch, *, feed: str = "sip"):
        self._fetch = fetch
        self.feed = feed
        self.skipped: list[str] = []  # bars, and spin-offs, that could not be placed

    def _pages(self, path: str, params: dict[str, str]) -> Iterable[dict[str, Any]]:
        params = dict(params)
        while True:
            page = self._fetch(path, params)
            yield page
            token = page.get("next_page_token")
            if not token:
                return
            params["page_token"] = token

    def daily_bars(
        self, symbols: Sequence[str], start: date, end: date, *, mapped_on: date | None = None
    ) -> dict[str, list[Bar]]:
        """Raw daily bars for ``symbols`` over ``start..end`` (inclusive).

        By default each ticker is read as it traded on each date. ``mapped_on`` instead reads
        each ticker as the security that held it on that date, through any earlier tickers
        that security had (used to recover a company's history from its later ticker).
        """
        out: dict[str, list[Bar]] = {s: [] for s in symbols}
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start.isoformat(),
            "end": end_param(end, utc_now()),
            "adjustment": "raw",
            # Never today's holder of the ticker: either the ticker as it traded on each
            # date, or the security that held it on a chosen date.
            "asof": "-" if mapped_on is None else mapped_on.isoformat(),
            "feed": self.feed,
            "limit": "10000",
            "sort": "asc",
        }
        source = f"alpaca:{self.feed}"
        for page in self._pages("/v2/stocks/bars", params):
            for symbol, rows in (page.get("bars") or {}).items():
                for r in rows:
                    bar = parse_bar(symbol, r, source)
                    if bar is None:
                        self.skipped.append(f"{symbol} {r.get('t')}")
                    else:
                        out.setdefault(symbol, []).append(bar)
        return out

    def minute_rows(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        """Raw one-minute bars, extended hours included, by ticker as it traded then."""
        params = {
            "symbols": symbol,
            "timeframe": "1Min",
            "start": start.isoformat(),
            "end": end_param(end, utc_now()),
            "adjustment": "raw",
            "asof": "-",
            "feed": self.feed,
            "limit": "10000",
            "sort": "asc",
        }
        pages = self._pages("/v2/stocks/bars", params)
        return [r for page in pages for r in (page.get("bars") or {}).get(symbol, [])]

    def quote_rows(self, symbol: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Every change of the national best bid and offer from ``start`` to ``end``."""
        params = {
            "symbols": symbol,
            "start": require_utc(start).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": require_utc(end).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "asof": "-",
            "feed": self.feed,
            "limit": "10000",
            "sort": "asc",
        }
        pages = self._pages("/v2/stocks/quotes", params)
        return [r for page in pages for r in (page.get("quotes") or {}).get(symbol, [])]

    def auction_days(
        self, symbols: Sequence[str], start: date, end: date
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Each symbol's raw auction record for each day, by ticker as it traded then."""
        params = {
            "symbols": ",".join(symbols),
            "start": start.isoformat(),
            "end": end_param(end, utc_now()),
            "asof": "-",
            "feed": self.feed,
            "limit": "10000",
            "sort": "asc",
        }
        for page in self._pages("/v2/stocks/auctions", params):
            for symbol, days in (page.get("auctions") or {}).items():
                for day in days:
                    yield symbol, day

    def opening_auctions(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        listing: Callable[[str, date], str] | None = None,
    ) -> dict[str, list[OpeningAuction]]:
        """Each session's opening-auction price over ``start..end``, read by ticker as it
        traded on each date (like ``daily_bars``). ``listing`` gives the codes of the only
        exchange whose auction counts; without it the largest print of any exchange does."""
        source = f"alpaca:{self.feed}:auction"
        # A day may be split across pages: put its prints together before choosing one.
        whole: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for symbol, day in self.auction_days(symbols, start, end):
            whole.setdefault((symbol, str(day["d"])), []).extend(day.get("o") or [])
        out: dict[str, list[OpeningAuction]] = {s: [] for s in symbols}
        for (symbol, d), prints in sorted(whole.items()):
            if listing is not None:
                codes = listing(symbol, date.fromisoformat(d))
                prints = [p for p in prints if str(p.get("x") or "?") in codes]
            a = parse_opening_auction(symbol, {"d": d, "o": prints}, source)
            if a is not None:
                out.setdefault(symbol, []).append(a)
        return out

    def corporate_actions(
        self, symbols: Sequence[str], start: date, end: date
    ) -> list[CorporateAction]:
        params = {
            "symbols": ",".join(symbols),
            "types": "forward_split,reverse_split,cash_dividend,spin_off",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": "1000",
        }
        out: list[CorporateAction] = []
        dividends: list[dict[str, Any]] = []
        spin_offs: list[dict[str, Any]] = []
        for page in self._pages("/v1/corporate-actions", params):
            groups = page.get("corporate_actions") or {}
            for key in ("forward_splits", "reverse_splits"):
                out.extend(parse_split(r) for r in groups.get(key) or [])
            dividends.extend(groups.get("cash_dividends") or [])
            spin_offs.extend(groups.get("spin_offs") or [])
        out.extend(parse_dividend(r) for r in distinct_dividends(dividends))
        for r in {str(x["id"]): x for x in spin_offs}.values():
            action = self._spin_off(r)
            if action is not None:
                out.append(action)
        return out

    def _spin_off(self, r: dict[str, Any]) -> CorporateAction | None:
        old_rate, new_rate = float(r["source_rate"]), float(r["new_rate"])
        if old_rate <= 0 or new_rate <= 0:
            raise AlpacaError(f"bad spin-off rates {r}")
        return self.spin_off(
            f"alpaca:{r['id']}",
            str(r["source_symbol"]),
            str(r["new_symbol"]).removesuffix(".WI"),
            new_rate / old_rate,
            date.fromisoformat(str(r["ex_date"])),
            record_date=_opt_date(r.get("record_date")),
            payable_date=_opt_date(r.get("payable_date")),
        )

    def spin_off(
        self,
        ident: str,
        parent: str,
        new: str,
        ratio: float,
        ex: date,
        *,
        origin: str = "alpaca",
        record_date: date | None = None,
        payable_date: date | None = None,
        priced_on: date | None = None,
    ) -> CorporateAction | None:
        """A spin-off as a cash distribution per ``parent`` share: ``ratio`` shares of
        ``new`` at its open on the ex-date. None, and listed in ``skipped``, if ``new`` has
        no bar on the ex-date.

        With ``priced_on`` (for a company that first traded after the ex-date), the open
        that day values it, and the action is known only from then: it still applies on
        the ex-date, but no decision before ``priced_on`` can see it."""
        session = calendar.session_on_or_after(priced_on or ex)
        bars = self.daily_bars([new], session, session).get(new, [])
        first = next((b for b in bars if b.session == session), None)
        if first is None:
            # Valuing it at a later open would use a price not yet known at the ex-date.
            self.skipped.append(f"spin-off {parent} {ex} -> {new}: no {new} bar on {session}")
            return None
        return CorporateAction(
            id=ident,
            symbol=parent,
            kind="cash_dividend",
            ex_date=ex,
            ratio=None,
            cash=ratio * first.open,
            record_date=record_date,
            payable_date=payable_date,
            source=f"{origin}:spin_off:{new}:{ratio:g}x{first.open:g}",
            available_at=_known_from(max(ex, priced_on or ex)),
        )


def session_of(timestamp: str) -> date:
    """The New York trading date of an Alpaca bar timestamp such as 2016-01-04T05:00:00Z."""
    ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return ts.astimezone(NEW_YORK).date()


def _timestamp(text: str) -> datetime:
    """A UTC time from an Alpaca trade timestamp, which may carry nanoseconds."""
    stamp, _, rest = text.replace("Z", "").partition(".")
    micros = (rest + "000000")[:6]
    return datetime.fromisoformat(f"{stamp}.{micros}+00:00")


def parse_bar(symbol: str, r: dict[str, Any], source: str) -> Bar | None:
    session = session_of(str(r["t"]))
    if not calendar.is_session(session):
        return None
    if float(r["v"]) <= 0 and not r.get("n"):
        # No trades: the vendor carries a retired ticker's last price forward this way.
        return None
    return Bar(
        symbol=symbol,
        session=session,
        open=float(r["o"]),
        high=float(r["h"]),
        low=float(r["l"]),
        close=float(r["c"]),
        volume=float(r["v"]),
        vwap=float(r["vw"]) if r.get("vw") is not None else None,
        trade_count=int(r["n"]) if r.get("n") is not None else None,
        source=source,
        available_at=calendar.session_close(session),
    )


def parse_opening_auction(symbol: str, day: dict[str, Any], source: str) -> OpeningAuction | None:
    """The opening auction of one day's record. The listing exchange prints its auction
    with condition "O" and repeats it as its official open ("Q", same exchange, price and
    size); other venues' "Q" prints are small lots. An "O" print confirmed that way is
    taken, else the largest "O" print. Known from the print's own time."""
    session = date.fromisoformat(str(day["d"]))
    opening = day.get("o") or []
    prints = [
        p
        for p in opening
        if p.get("c") == "O" and float(p.get("p") or 0) > 0 and float(p.get("s") or 0) > 0
    ]
    if not prints or not calendar.is_session(session):
        return None
    official = {(q.get("x"), q.get("p"), q.get("s")) for q in opening if q.get("c") == "Q"}
    confirmed = [p for p in prints if (p.get("x"), p.get("p"), p.get("s")) in official]
    p = max(confirmed or prints, key=lambda p: (float(p["s"]), str(p.get("x", ""))))
    known = calendar.session_open(session)
    if p.get("t"):
        known = max(known, _timestamp(str(p["t"])))
    return OpeningAuction(
        symbol=symbol,
        session=session,
        price=float(p["p"]),
        size=float(p["s"]),
        exchange=str(p.get("x", "")),
        source=source,
        available_at=known,
    )


def _opt_date(v: Any) -> date | None:
    return date.fromisoformat(str(v)) if v else None


def _known_from(ex_date: date) -> datetime:
    return calendar.session_open(calendar.session_on_or_after(ex_date))


def parse_split(r: dict[str, Any]) -> CorporateAction:
    old, new = float(r["old_rate"]), float(r["new_rate"])
    if old <= 0 or new <= 0:
        raise AlpacaError(f"bad split rates {r}")
    ex = date.fromisoformat(str(r["ex_date"]))
    return CorporateAction(
        id=f"alpaca:{r['id']}",
        symbol=str(r["symbol"]),
        kind="split",
        ex_date=ex,
        ratio=new / old,
        cash=None,
        record_date=_opt_date(r.get("record_date")),
        payable_date=_opt_date(r.get("payable_date")),
        source="alpaca",
        available_at=_known_from(ex),
    )


def distinct_dividends(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per payment: the API repeats a payment once for each security (CUSIP)
    that has used the ticker, identical in amount, type and dates. Separate payments on
    one ex-date differ in amount or type and are all kept. Ties keep the smallest id."""
    kept: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in sorted(rows, key=lambda x: str(x["id"])):
        key = (r["symbol"], r["ex_date"], float(r["rate"]), bool(r.get("special")),
               r.get("record_date"), r.get("payable_date"))  # fmt: skip
        kept.setdefault(key, r)
    return list(kept.values())


def parse_dividend(r: dict[str, Any]) -> CorporateAction:
    ex = date.fromisoformat(str(r["ex_date"]))
    return CorporateAction(
        id=f"alpaca:{r['id']}",
        symbol=str(r["symbol"]),
        kind="cash_dividend",
        ex_date=ex,
        ratio=None,
        cash=float(r["rate"]),
        record_date=_opt_date(r.get("record_date")),
        payable_date=_opt_date(r.get("payable_date")),
        source="alpaca",
        available_at=_known_from(ex),
    )
