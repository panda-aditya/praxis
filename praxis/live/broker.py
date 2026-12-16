"""The broker: Alpaca's **paper** trading API, and nothing else.

``AlpacaPaperBroker`` talks to ``paper-api.alpaca.markets`` over plain HTTPS and refuses
any other host, so no code path here can reach a live-money account. Everything the live
job needs from a broker is in the :class:`Broker` protocol, which the tests implement with
an in-memory fake.

Quantities and prices come back from Alpaca as decimal strings and stay ``Decimal``.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

from praxis.calendar import NEW_YORK
from praxis.config import AlpacaKeys
from praxis.timeutil import from_iso

PAPER_URL = "https://paper-api.alpaca.markets"

Side = Literal["buy", "sell"]


class BrokerError(RuntimeError):
    pass


class DuplicateOrderError(BrokerError):
    """The broker already has an order with this ``client_order_id``."""


class OrderRefused(BrokerError):
    """The broker answered and refused the order (for example, not enough buying power or
    not shortable). Unlike a network error, it certainly does not have the order."""


@dataclass(frozen=True)
class Account:
    equity: Decimal
    cash: Decimal
    status: str
    trading_blocked: bool
    shorting_enabled: bool
    buying_power: Decimal = Decimal(0)
    last_equity: Decimal | None = None  # equity at the previous session's close


@dataclass(frozen=True)
class Asset:
    symbol: str
    tradable: bool
    shortable: bool
    easy_to_borrow: bool


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: Decimal  # signed: negative for a short


@dataclass(frozen=True)
class BrokerOrder:
    id: str
    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    filled_qty: Decimal
    filled_avg_price: Decimal | None
    limit_price: Decimal | None
    time_in_force: str
    type: str
    status: str  # new, accepted, filled, partially_filled, canceled, expired, rejected, ...
    submitted_at: datetime | None
    extended_hours: bool = False

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES


# Statuses after which an order can never fill. The run's preflight treats every other
# status the broker lists as open, including ones this code does not know.
FINAL_STATUSES = frozenset(
    {"filled", "canceled", "expired", "rejected", "replaced", "done_for_day"}
)

OPEN_STATUSES = frozenset(
    {"new", "accepted", "pending_new", "accepted_for_bidding", "partially_filled", "held"}
    | {"pending_cancel", "pending_replace", "calculated"}
)


@dataclass(frozen=True)
class NewOrder:
    """A limit order, as sent. ``limit_price`` is the risk-checked protection price and
    ``client_order_id`` is deterministic, so a resend is refused. ``time_in_force`` is
    ``day`` (from 16 December 2026) or ``opg`` (the opening auction only, before)."""

    client_order_id: str
    symbol: str
    side: Side
    qty: int
    limit_price: Decimal
    time_in_force: str

    def __post_init__(self) -> None:
        if self.time_in_force not in ("day", "opg"):
            raise ValueError(f"time in force {self.time_in_force!r} is not day or opg")


class Broker(Protocol):
    def account(self) -> Account: ...
    def positions(self) -> list[Position]: ...
    def orders(
        self, *, after: datetime | None = None, status: str = "all"
    ) -> list[BrokerOrder]: ...
    def order_by_client_id(self, client_order_id: str) -> BrokerOrder | None: ...
    def asset(self, symbol: str) -> Asset | None: ...
    def submit(self, order: NewOrder) -> BrokerOrder: ...
    def cancel(self, order_id: str) -> None: ...


def parse_time(text: str) -> datetime:
    """Alpaca's timestamps, which can carry nanoseconds, to the microsecond."""
    m = re.fullmatch(r"(.*T\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)", text)
    if not m:
        raise BrokerError(f"unexpected timestamp {text!r}")
    frac = (m.group(2) or "")[:7]
    zone = "+00:00" if m.group(3) == "Z" else m.group(3)
    return from_iso(m.group(1) + frac + zone)


def _dec(x: Any) -> Decimal | None:
    return None if x is None or x == "" else Decimal(str(x))


def parse_order(r: dict[str, Any]) -> BrokerOrder:
    side = r["side"]
    if side not in ("buy", "sell"):
        raise BrokerError(f"unexpected order side {side!r}")
    return BrokerOrder(
        id=r["id"],
        client_order_id=r["client_order_id"],
        symbol=r["symbol"],
        side=side,
        qty=Decimal(str(r["qty"])),
        filled_qty=_dec(r.get("filled_qty")) or Decimal(0),
        filled_avg_price=_dec(r.get("filled_avg_price")),
        limit_price=_dec(r.get("limit_price")),
        time_in_force=r.get("time_in_force", ""),
        type=r.get("type") or r.get("order_type") or "",
        status=r["status"],
        submitted_at=parse_time(r["submitted_at"]) if r.get("submitted_at") else None,
        extended_hours=bool(r.get("extended_hours", False)),
    )


def parse_position(r: dict[str, Any]) -> Position:
    qty = abs(Decimal(str(r["qty"])))
    return Position(r["symbol"], qty if r.get("side", "long") == "long" else -qty)


class AlpacaPaperBroker:
    def __init__(
        self,
        keys: AlpacaKeys,
        *,
        base_url: str = PAPER_URL,
        retries: int = 4,
        pause: float = 1.0,
    ) -> None:
        if base_url != PAPER_URL:
            raise BrokerError(f"refusing {base_url}: Praxis trades only the paper account")
        self._headers = {
            "APCA-API-KEY-ID": keys.key_id,
            "APCA-API-SECRET-KEY": keys.secret,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._retries = retries
        self._pause = pause

    def _call(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{PAPER_URL}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()
        # Only reads are retried blindly. A POST that may have reached the broker is never
        # resent here: the caller reconciles by client_order_id instead.
        attempts = self._retries + 1 if method == "GET" else 1
        for attempt in range(attempts):
            req = urllib.request.Request(url, data=data, headers=self._headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:300]
                if e.code == 404:
                    return None
                if e.code == 422 and "client_order_id" in detail:
                    raise DuplicateOrderError(detail) from None
                if e.code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                    time.sleep(self._pause * 2**attempt)
                    continue
                if method == "POST" and 400 <= e.code < 500 and e.code != 429:
                    raise OrderRefused(f"HTTP {e.code} for {method} {path}: {detail}") from None
                raise BrokerError(f"HTTP {e.code} for {method} {path}: {detail}") from None
            except (OSError, http.client.HTTPException) as e:
                if attempt + 1 < attempts:
                    time.sleep(self._pause * 2**attempt)
                    continue
                raise BrokerError(f"network error for {method} {path}: {e!r}") from None
        raise BrokerError(f"gave up on {method} {path}")  # pragma: no cover

    def account(self) -> Account:
        r = self._call("GET", "/v2/account")
        return Account(
            equity=Decimal(r["equity"]),
            cash=Decimal(r["cash"]),
            status=r["status"],
            trading_blocked=bool(r.get("trading_blocked")) or bool(r.get("account_blocked")),
            shorting_enabled=bool(r.get("shorting_enabled")),
            buying_power=Decimal(r.get("buying_power") or 0),
            last_equity=Decimal(r["last_equity"]) if r.get("last_equity") else None,
        )

    def positions(self) -> list[Position]:
        return [parse_position(r) for r in self._call("GET", "/v2/positions") or []]

    def daily_equity(self, start: date, end: date) -> list[tuple[date, Decimal]]:
        """The account's equity at each session's close from ``start`` to ``end``, as
        Alpaca's portfolio history reports it (one point per session, stamped at midnight
        New York). Both ends are given: with only a start, the history stops a month
        after it."""
        r = self._call(
            "GET",
            "/v2/account/portfolio/history",
            {"timeframe": "1D", "start": start.isoformat(), "end": end.isoformat(),
             "intraday_reporting": "market_hours"},
        )  # fmt: skip
        out: list[tuple[date, Decimal]] = []
        for ts, eq in zip(r.get("timestamp") or [], r.get("equity") or [], strict=True):
            if eq is None:
                continue
            day = datetime.fromtimestamp(ts, UTC).astimezone(NEW_YORK).date()
            out.append((day, Decimal(str(eq))))
        return out

    def orders(self, *, after: datetime | None = None, status: str = "all") -> list[BrokerOrder]:
        """Every order submitted after ``after`` (or ever), newest first, 500 at a time.
        Each page ends where the next begins: the cursor is the last order's time plus a
        microsecond, because ``until`` is exclusive and timestamps are cut to microseconds,
        so orders that share the boundary time are fetched again rather than skipped."""
        out: dict[str, BrokerOrder] = {}
        until: str | None = None
        while True:
            params = {"status": status, "limit": "500", "direction": "desc", "nested": "false"}
            if after is not None:
                params["after"] = after.isoformat()
            if until:
                params["until"] = until
            raw = self._call("GET", "/v2/orders", params)
            if not isinstance(raw, list):
                raise BrokerError(f"listing orders returned {type(raw).__name__}, not a list")
            page = [parse_order(r) for r in raw]
            new = [o for o in page if o.id not in out]
            out.update((o.id, o) for o in new)
            if len(page) < 500:
                break
            last = page[-1].submitted_at
            if not new or last is None:
                raise BrokerError("cannot page past 500 orders submitted in one microsecond")
            until = (last + timedelta(microseconds=1)).isoformat()
        first = datetime.min.replace(tzinfo=UTC)
        return sorted(out.values(), key=lambda o: (o.submitted_at or first, o.id))

    def order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        r = self._call("GET", "/v2/orders:by_client_order_id", {"client_order_id": client_order_id})
        return None if r is None else parse_order(r)

    def asset(self, symbol: str) -> Asset | None:
        r = self._call("GET", f"/v2/assets/{urllib.parse.quote(symbol)}")
        if r is None:
            return None
        return Asset(
            symbol=r["symbol"],
            tradable=bool(r.get("tradable")),
            shortable=bool(r.get("shortable")),
            easy_to_borrow=bool(r.get("easy_to_borrow")),
        )

    def cancel(self, order_id: str) -> None:
        self._call("DELETE", f"/v2/orders/{urllib.parse.quote(order_id)}")

    def submit(self, order: NewOrder) -> BrokerOrder:
        r = self._call(
            "POST",
            "/v2/orders",
            body={
                "symbol": order.symbol,
                "qty": str(order.qty),
                "side": order.side,
                "type": "limit",
                "time_in_force": order.time_in_force,
                "extended_hours": False,
                "limit_price": str(order.limit_price),
                "client_order_id": order.client_order_id,
            },
        )
        return parse_order(r)
