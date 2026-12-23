"""UTC timestamp helpers. Every stored time in Praxis is timezone-aware UTC."""

from __future__ import annotations

from datetime import UTC, datetime


class LookAheadError(RuntimeError):
    """Something was read for a decision taken before it was known."""


def require_utc(ts: datetime) -> datetime:
    """Return ``ts`` in UTC; raise on a naive datetime rather than guess its zone."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(f"naive datetime {ts!r}: point-in-time code needs an explicit zone")
    return ts.astimezone(UTC)


def to_iso(ts: datetime) -> str:
    """ISO 8601 text in UTC, to the second. Text comparison of these orders correctly."""
    return require_utc(ts).replace(microsecond=0).isoformat()


def from_iso(text: str) -> datetime:
    return require_utc(datetime.fromisoformat(text))


def utc_now() -> datetime:
    return datetime.now(UTC)
