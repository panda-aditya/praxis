"""Binance's public spot market data: endpoints, stream names and the book snapshot.

Everything here is public and read-only: no account and no key. The two hosts serve
market data only (``data-stream.binance.vision`` for WebSocket streams,
``data-api.binance.vision`` for REST); nothing on them can place an order.
"""

from __future__ import annotations

import urllib.request
from collections.abc import Iterable

STREAM_URL = "wss://data-stream.binance.vision"
REST_URL = "https://data-api.binance.vision"
SNAPSHOT_LIMIT = 5000  # price levels per side; request weight 250


def stream_names(symbols: Iterable[str]) -> list[str]:
    """The diff-depth stream (every 100 ms) and the trade stream of each symbol."""
    names = []
    for s in symbols:
        names += [f"{s.lower()}@depth@100ms", f"{s.lower()}@trade"]
    return names


def combined_url(symbols: Iterable[str], base: str = STREAM_URL) -> str:
    """One connection carrying every stream, each message wrapped as
    ``{"stream": <name>, "data": <payload>}``."""
    return f"{base}/stream?streams=" + "/".join(stream_names(symbols))


def fetch_snapshot(
    symbol: str, limit: int = SNAPSHOT_LIMIT, base: str = REST_URL, timeout: float = 30.0
) -> str:
    """The order book's top ``limit`` levels per side and its ``lastUpdateId``, as the
    exact text Binance sent."""
    url = f"{base}/api/v3/depth?symbol={symbol.upper()}&limit={limit}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text: str = response.read().decode()
    return text
