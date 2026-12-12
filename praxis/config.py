"""Settings from the environment, with an optional local ``.env`` file.

Secrets are read here and nowhere else, and are never printed or logged. A value already
in the environment wins over the ``.env`` file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class MissingSettingError(RuntimeError):
    pass


def load_dotenv(path: Path | None = None) -> None:
    """Load ``KEY=VALUE`` lines into the environment without overriding existing values."""
    path = path or REPO_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class AlpacaKeys:
    key_id: str
    secret: str

    def __repr__(self) -> str:  # never show the secret
        return "AlpacaKeys(key_id=<set>, secret=<set>)"


def alpaca_keys() -> AlpacaKeys:
    load_dotenv()
    key_id = os.environ.get("APCA_API_KEY_ID", "")
    secret = os.environ.get("APCA_API_SECRET_KEY", "")
    if not key_id or not secret:
        raise MissingSettingError(
            "Alpaca keys not set: put APCA_API_KEY_ID and APCA_API_SECRET_KEY in the "
            "environment or in .env (paper-trading keys work for market data)"
        )
    return AlpacaKeys(key_id, secret)


# EDGAR asks automated clients to identify themselves. Set SEC_USER_AGENT to
# "<name> <contact email>" for heavy use; the default identifies the project only.
DEFAULT_SEC_USER_AGENT = "Praxis-Research contact@example.com"


def sec_user_agent() -> str:
    load_dotenv()
    return os.environ.get("SEC_USER_AGENT", "").strip() or DEFAULT_SEC_USER_AGENT
