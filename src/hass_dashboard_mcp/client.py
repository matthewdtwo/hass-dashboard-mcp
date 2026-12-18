"""Async Home Assistant WebSocket client for Lovelace dashboard management."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path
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


def build_http_url(hass_url: str) -> str:
    """Convert an HTTP(S)/WS(S) Home Assistant base URL into its HTTP(S) base URL."""
    raw = hass_url.strip().rstrip("/")
    if not raw:
        raise ValueError("HASS_URL must not be empty.")

    parsed = urlparse(raw)
    if parsed.scheme in ("http", "ws"):
        http_scheme = "http"
    elif parsed.scheme in ("https", "wss"):
        http_scheme = "https"
    else:
        raise ValueError(f"Unsupported HASS_URL scheme: {parsed.scheme!r}")

    path = parsed.path.rstrip("/")
    if path.endswith("/api/websocket"):
        path = path[: -len("/api/websocket")]

    return urlunparse((http_scheme, parsed.netloc, path, "", "", ""))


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
        self.http_url = build_http_url(self.hass_url)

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

    async def upload_image(self, file_path: str) -> dict[str, Any]:
        """Upload a local image file to Home Assistant via /api/image/upload."""
        resolved = Path(file_path).expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Image file not found: {resolved}")

        data = resolved.read_bytes()
        mime_type, _ = mimetypes.guess_type(resolved.name)
        mime_type = mime_type or "application/octet-stream"
        boundary = f"----HassDashboardMCP{uuid.uuid4().hex}"

        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{resolved.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")

        req = urllib.request.Request(
            f"{self.http_url}/api/image/upload",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
        )

        def _do_upload() -> dict[str, Any]:
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise HassWebSocketError(f"Image upload failed [{exc.code}]: {detail}") from exc
            except urllib.error.URLError as exc:
                raise HassWebSocketError(f"Image upload failed: {exc.reason}") from exc

        result = await asyncio.to_thread(_do_upload)
        image_id = result.get("id")
        if image_id:
            result.setdefault("media_content_id", f"media-source://image_upload/{image_id}")
            result.setdefault("media_content_type", mime_type)
        return result
