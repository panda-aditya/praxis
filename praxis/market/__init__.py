"""Intraday prices for the traded ETFs: minute bars, closing auctions and sampled quotes."""

from __future__ import annotations

from datetime import date

# The development period. Later prices are locked (``praxis.holdout``).
DEVELOPMENT = (date(2016, 1, 4), date(2023, 12, 29))

TRADED = ("QQQ", "SPY", "IWM", "DIA", "SOXX")
PLACEBOS = ("XLP", "VIG", "USMV", "MDY")
MINUTE_SYMBOLS = TRADED + PLACEBOS
# Needed only for their own daily returns, to carry reported assets forward.
DIREXION = ("SPXL", "SPXS", "TNA", "TZA", "SOXL", "SOXS")
