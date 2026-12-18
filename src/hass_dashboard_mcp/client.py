"""Async Home Assistant WebSocket client for Lovelace dashboard management."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlparse, urlunparse

import websockets


class HassWebSocketError(RuntimeError):
    """Raised when Home Assistant WebSocket authentication or command execution fails."""


def build_ws_url(hass_url: str) -> str:
    """Convert an HTTP(S) Home Assistant base URL into its WebSocket API URL."""
    raw = hass_url.strip().rstrip("/")
    if not raw:
        raise ValueError("HASS_URL must not be empty.")

    parsed = urlparse(raw)
    if parsed.scheme in ("http", "ws"):
        ws_scheme = "ws"
    elif parsed.scheme in ("https", "wss"):
        ws_scheme = "wss"
    else:
        raise ValueError(f"Unsupported HASS_URL scheme: {parsed.scheme!r}")

    path = parsed.path.rstrip("/")
    if not path.endswith("/api/websocket"):
        path = f"{path}/api/websocket"

    return urlunparse((ws_scheme, parsed.netloc, path, "", "", ""))


class HassClient:
    """Minimal one-shot WebSocket client for Home Assistant commands."""

    def __init__(self, hass_url: str | None = None, token: str | None = None) -> None:
        self.hass_url = (hass_url or os.environ.get("HASS_URL", "")).strip()
        self.token = (token or os.environ.get("HASS_TOKEN", "")).strip()
        if not self.hass_url:
            raise ValueError("HASS_URL environment variable is required.")
        if not self.token:
            raise ValueError("HASS_TOKEN environment variable is required.")
        self.ws_url = build_ws_url(self.hass_url)

    async def send_command(self, command_type: str, **payload: Any) -> Any:
        """Connect, authenticate, send a single WebSocket command, and return its result."""
        async with websockets.connect(self.ws_url, max_size=None) as ws:
            hello = json.loads(await ws.recv())
            if hello.get("type") != "auth_required":
                raise HassWebSocketError(f"Unexpected handshake message: {hello}")

            await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
            auth_resp = json.loads(await ws.recv())
            if auth_resp.get("type") != "auth_ok":
                msg = auth_resp.get("message", "Authentication failed")
                raise HassWebSocketError(f"Home Assistant auth failed: {msg}")

            message = {"id": 1, "type": command_type, **payload}
            await ws.send(json.dumps(message))

            while True:
                raw_resp = await ws.recv()
                resp = json.loads(raw_resp)
                if resp.get("id") != 1:
                    continue
                if not resp.get("success", False):
                    err = resp.get("error") or {}
                    code = err.get("code", "unknown")
                    err_msg = err.get("message", "Unknown error")
                    raise HassWebSocketError(f"{command_type} failed [{code}]: {err_msg}")
                return resp.get("result")
