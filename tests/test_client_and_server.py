"""Unit tests for hass_dashboard_mcp."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hass_dashboard_mcp.client import HassClient, HassWebSocketError, build_ws_url
from hass_dashboard_mcp import server


class FakeWebSocket:
    """Minimal async context manager simulating Home Assistant's WebSocket API."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = [json.dumps(r) for r in responses]
        self.sent: list[dict[str, Any]] = []

    async def __aenter__(self) -> FakeWebSocket:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def recv(self) -> str:
        return self._responses.pop(0)

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))


def test_build_ws_url() -> None:
    assert build_ws_url("https://homeassistant.example.com") == "wss://homeassistant.example.com/api/websocket"
    assert build_ws_url("http://192.168.1.10:8123/") == "ws://192.168.1.10:8123/api/websocket"
    assert build_ws_url("wss://homeassistant.example.com/api/websocket") == "wss://homeassistant.example.com/api/websocket"

    with pytest.raises(ValueError):
        build_ws_url("ftp://example.com")


@pytest.mark.asyncio
async def test_hass_client_send_command_success() -> None:
    fake_ws = FakeWebSocket(
        [
            {"type": "auth_required", "ha_version": "2026.1.0"},
            {"type": "auth_ok", "ha_version": "2026.1.0"},
            {"id": 99, "type": "event", "event": {}},
            {"id": 1, "type": "result", "success": True, "result": [{"id": "wall", "title": "Wall"}]},
        ]
    )

    with patch("hass_dashboard_mcp.client.websockets.connect", return_value=fake_ws):
        client = HassClient(hass_url="https://homeassistant.example.com", token="secret-token")
        result = await client.send_command("lovelace/dashboards/list")

    assert result == [{"id": "wall", "title": "Wall"}]
    assert fake_ws.sent[0] == {"type": "auth", "access_token": "secret-token"}
    assert fake_ws.sent[1] == {"id": 1, "type": "lovelace/dashboards/list"}


@pytest.mark.asyncio
async def test_hass_client_auth_failure() -> None:
    fake_ws = FakeWebSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_invalid", "message": "Invalid access token"},
        ]
    )

    with patch("hass_dashboard_mcp.client.websockets.connect", return_value=fake_ws):
        client = HassClient(hass_url="https://homeassistant.example.com", token="bad-token")
        with pytest.raises(HassWebSocketError, match="Invalid access token"):
            await client.send_command("lovelace/dashboards/list")


@pytest.mark.asyncio
async def test_hass_client_command_error() -> None:
    fake_ws = FakeWebSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": False, "error": {"code": "not_found", "message": "Config not found"}},
        ]
    )

    with patch("hass_dashboard_mcp.client.websockets.connect", return_value=fake_ws):
        client = HassClient(hass_url="https://homeassistant.example.com", token="secret-token")
        with pytest.raises(HassWebSocketError, match="not_found"):
            await client.send_command("lovelace/config", url_path="missing")


@pytest.mark.asyncio
async def test_server_tools_delegate_to_client() -> None:
    mock_client = AsyncMock()
    mock_client.send_command.side_effect = [
        [{"id": "wall", "url_path": "wall-panel"}],
        {"views": [{"title": "Home"}]},
        None,
    ]

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        dashboards = await server.list_dashboards()
        config = await server.get_dashboard_config(url_path="wall-panel")
        saved = await server.save_dashboard_config(config={"views": []}, url_path="wall-panel")

    assert dashboards == [{"id": "wall", "url_path": "wall-panel"}]
    assert config == {"views": [{"title": "Home"}]}
    assert saved == {"saved": True, "url_path": "wall-panel"}
    assert mock_client.send_command.call_count == 3
