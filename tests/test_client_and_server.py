"""Unit tests for hass_dashboard_mcp."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hass_dashboard_mcp.client import HassClient, HassWebSocketError, build_http_url, build_ws_url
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


@pytest.mark.asyncio
async def test_save_dashboard_config_from_file(tmp_path: Any) -> None:
    cfg_file = tmp_path / "dash.json"
    cfg_file.write_text(json.dumps({"views": [{"title": "Compact"}]}), encoding="utf-8")

    mock_client = AsyncMock()
    mock_client.send_command.return_value = None

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        res = await server.save_dashboard_config_from_file(
            file_path=str(cfg_file),
            url_path="dashboard-experimental",
        )

    assert res["saved"] is True
    assert res["url_path"] == "dashboard-experimental"
    mock_client.send_command.assert_called_once_with(
        "lovelace/config/save",
        config={"views": [{"title": "Compact"}]},
        url_path="dashboard-experimental",
    )


@pytest.mark.asyncio
async def test_save_dashboard_view() -> None:
    mock_client = AsyncMock()
    mock_client.send_command.side_effect = [
        {"title": "Exp", "views": [{"title": "Old"}, {"title": "Keep"}]},
        None,
    ]

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        res = await server.save_dashboard_view(
            view_index=0,
            view={"title": "New"},
            url_path="dashboard-experimental",
        )

    assert res == {"saved": True, "url_path": "dashboard-experimental", "view_index": 0}
    assert mock_client.send_command.call_args_list[1].kwargs["config"] == {
        "title": "Exp",
        "views": [{"title": "New"}, {"title": "Keep"}],
    }


def test_guard_large_result_spills_to_file() -> None:
    small = {"ok": True}
    assert server._guard_large_result(small, max_bytes=100) == small

    big = {"data": "x" * 500}
    spilled = server._guard_large_result(big, max_bytes=100)
    assert spilled["truncated"] is True
    assert spilled["size_bytes"] > 500
    from pathlib import Path
    p = Path(spilled["file_path"])
    try:
        assert json.loads(p.read_text(encoding="utf-8")) == big
    finally:
        p.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_upload_image(tmp_path: Any) -> None:
    assert build_http_url("https://homeassistant.example.com/api/websocket") == "https://homeassistant.example.com"
    img = tmp_path / "bg.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")

    class FakeHTTPResponse:
        def __enter__(self) -> FakeHTTPResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"id": "abc123", "name": "bg.jpg"}).encode("utf-8")

    with patch("hass_dashboard_mcp.client.urllib.request.urlopen", return_value=FakeHTTPResponse()) as mock_open:
        client = HassClient(hass_url="https://homeassistant.example.com", token="secret-token")
        result = await client.upload_image(str(img))

    assert result["id"] == "abc123"
    assert result["media_content_id"] == "media-source://image_upload/abc123"
    assert result["media_content_type"] == "image/jpeg"
    req = mock_open.call_args.args[0]
    assert req.full_url == "https://homeassistant.example.com/api/image/upload"
    assert req.headers["Authorization"] == "Bearer secret-token"


@pytest.mark.asyncio
async def test_list_and_get_dashboard_views() -> None:
    mock_client = AsyncMock()
    mock_client.send_command.return_value = {
        "views": [
            {"title": "Home", "path": "home", "type": "sections", "icon": "mdi:home", "sections": [{}, {}]},
            {"title": "Office", "path": "office", "cards": [{}]},
        ]
    }
    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        summary = await server.list_dashboard_views(url_path="wall-panel")
        view = await server.get_dashboard_view(view_index=1, url_path="wall-panel")

    assert summary == [
        {"index": 0, "title": "Home", "path": "home", "type": "sections", "icon": "mdi:home", "card_count": 0, "section_count": 2},
        {"index": 1, "title": "Office", "path": "office", "type": None, "icon": None, "card_count": 1, "section_count": 0},
    ]
    assert view == {"title": "Office", "path": "office", "cards": [{}]}


@pytest.mark.asyncio
async def test_upload_image_base64_and_remote_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    monkeypatch.setenv("HASS_MCP_ALLOW_LOCAL_FILES", "false")

    # Local file reads and temp-file spill should be disabled in remote HTTP mode
    big = {"data": "x" * 500}
    assert server._guard_large_result(big, max_bytes=100) == big

    with pytest.raises(PermissionError, match="remote HTTP mode"):
        await server.save_dashboard_config_from_file(file_path="/etc/hosts")

    with pytest.raises(PermissionError, match="remote HTTP mode"):
        await server.upload_image(file_path="/etc/hosts")

    mock_client = AsyncMock()
    mock_client.upload_image_bytes.return_value = {"id": "img1", "media_content_id": "media-source://image_upload/img1"}
    raw = b"\x89PNG\r\n\x1a\nfake"
    b64 = base64.b64encode(raw).decode("ascii")
    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        res = await server.upload_image(data_base64=f"data:image/png;base64,{b64}", filename="bg.png")

    assert res["id"] == "img1"
    mock_client.upload_image_bytes.assert_called_once_with(raw, "bg.png", mime_type="image/png")


@pytest.mark.asyncio
async def test_get_dashboard_outline_and_node() -> None:
    sample = {
        "title": "Exp",
        "views": [
            {
                "title": "Overview",
                "path": "overview",
                "type": "sections",
                "sections": [
                    {
                        "type": "grid",
                        "cards": [
                            {"type": "heading", "heading": "Status"},
                            {
                                "type": "vertical-stack",
                                "cards": [
                                    {"type": "custom:mushroom-chips-card", "chips": [{}, {}, {}]},
                                    {
                                        "type": "conditional",
                                        "conditions": [],
                                        "card": {"type": "tile", "entity": "lock.front_door"},
                                    },
                                ],
                            },
                        ],
                    }
                ],
            }
        ],
    }
    mock_client = AsyncMock()
    mock_client.send_command.return_value = sample

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        outline = await server.get_dashboard_outline(url_path="dashboard-experimental")
        node = await server.get_dashboard_node(
            pointer="/views/0/sections/0/cards/1/cards/1/card",
            url_path="dashboard-experimental",
        )

    sec = outline["views"][0]["sections"][0]
    assert sec["pointer"] == "/views/0/sections/0"
    assert sec["heading"] == "Status"
    assert sec["cards"][1]["cards"][0]["pointer"] == "/views/0/sections/0/cards/1/cards/0"
    assert sec["cards"][1]["cards"][0]["chip_count"] == 3
    assert sec["cards"][1]["cards"][1]["card"]["pointer"] == "/views/0/sections/0/cards/1/cards/1/card"
    assert node["value"] == {"type": "tile", "entity": "lock.front_door"}

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        with pytest.raises(KeyError, match="not found"):
            await server.get_dashboard_node(pointer="/views/99", url_path="dashboard-experimental")


@pytest.mark.asyncio
async def test_patch_dashboard_config_apply_and_dry_run() -> None:
    initial = {
        "views": [
            {
                "title": "Main",
                "cards": [
                    {"type": "tile", "entity": "light.a"},
                    {"type": "tile", "entity": "light.b"},
                ],
            }
        ]
    }
    ops = [
        {"op": "replace", "path": "/views/0/cards/0/entity", "value": "light.c"},
        {"op": "move", "from": "/views/0/cards/1", "path": "/views/0/cards/0"},
    ]

    mock_client = AsyncMock()
    mock_client.send_command.side_effect = [initial, initial, None]

    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        dry = await server.patch_dashboard_config(ops, url_path="wall", dry_run=True)
        applied = await server.patch_dashboard_config(ops, url_path="wall", dry_run=False)

    assert dry["saved"] is False
    assert dry["dry_run"] is True
    assert dry["operations_applied"] == 2
    assert "light.c" in dry["diff"]

    assert applied["saved"] is True
    assert applied["operations_applied"] == 2
    saved_cfg = mock_client.send_command.call_args_list[2].kwargs["config"]
    assert saved_cfg["views"][0]["cards"] == [
        {"type": "tile", "entity": "light.b"},
        {"type": "tile", "entity": "light.c"},
    ]


@pytest.mark.asyncio
async def test_save_dashboard_section() -> None:
    mock_client = AsyncMock()
    mock_client.send_command.side_effect = [
        {"views": [{"title": "Home", "sections": [{"cards": [{"type": "old"}]}, {"cards": [{"type": "keep"}]}]}]},
        None,
    ]
    with patch("hass_dashboard_mcp.server._client", return_value=mock_client):
        res = await server.save_dashboard_section(
            view_index=0,
            section_index=0,
            section={"cards": [{"type": "new"}]},
            url_path="dashboard-experimental",
        )

    assert res == {"saved": True, "url_path": "dashboard-experimental", "view_index": 0, "section_index": 0}
    saved_cfg = mock_client.send_command.call_args_list[1].kwargs["config"]
    assert saved_cfg["views"][0]["sections"] == [{"cards": [{"type": "new"}]}, {"cards": [{"type": "keep"}]}]
