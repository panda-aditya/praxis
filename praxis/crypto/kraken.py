"""Kraken's REST signing and the WebSocket token the ``level3`` channel needs.

The API key needs only the "WebSocket interface" permission: no trading, funding or
withdrawal permissions. It lives in the recorder machine's environment, never in the repo.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.request

REST_URL = "https://api.kraken.com"
TOKEN_PATH = "/0/private/GetWebSocketsToken"
L3_URL = "wss://ws-l3.kraken.com/v2"
PUBLIC_URL = "wss://ws.kraken.com/v2"


def sign(path: str, nonce: str, post_data: str, secret: str) -> str:
    """Kraken's API-Sign: base64 HMAC-SHA512, keyed by the decoded secret, of the URI path
    followed by SHA256(nonce + POST data)."""
    message = path.encode("ascii") + hashlib.sha256((nonce + post_data).encode()).digest()
    mac = hmac.new(base64.b64decode(secret), message, hashlib.sha512)
    return base64.b64encode(mac.digest()).decode("ascii")


def websocket_token(key: str, secret: str, timeout: float = 30.0) -> str:
    """A fresh token for the private WebSocket feeds. Use it within 15 minutes."""
    nonce = str(time.time_ns() // 1_000_000)
    body = json.dumps({"nonce": nonce})
    request = urllib.request.Request(
        REST_URL + TOKEN_PATH,
        data=body.encode(),
        method="POST",
        headers={
            "API-Key": key,
            "API-Sign": sign(TOKEN_PATH, nonce, body, secret),
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        reply = json.loads(response.read())
    if reply.get("error"):
        raise RuntimeError(f"GetWebSocketsToken: {', '.join(reply['error'])}")
    token = reply["result"]["token"]
    if not isinstance(token, str) or not token:
        raise RuntimeError("GetWebSocketsToken returned no token")
    return token


def subscribe(channel: str, symbols: list[str], **params: object) -> str:
    return json.dumps(
        {"method": "subscribe", "params": {"channel": channel, "symbol": symbols, **params}}
    )
