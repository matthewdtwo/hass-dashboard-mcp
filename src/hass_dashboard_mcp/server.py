"""MCP server exposing Home Assistant Lovelace dashboard management tools."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from .client import HassClient

mcp = MCPServer("hass-dashboard-mcp")


def _client() -> HassClient:
    return HassClient()


@mcp.tool()
async def list_dashboards() -> list[dict[str, Any]]:
    """List all storage-mode Lovelace dashboards configured in Home Assistant.

    Note: The default Overview dashboard is not returned by this list; pass
    url_path=None to get_dashboard_config / save_dashboard_config to access it.
    """
    result = await _client().send_command("lovelace/dashboards/list")
    return result or []


@mcp.tool()
async def get_dashboard_config(
    url_path: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch the full Lovelace configuration (views, cards, sections) for a dashboard.

    Args:
        url_path: Dashboard URL path (e.g. 'lovelace-wall'). Omit or pass null for
            the default Overview dashboard.
        force: Bypass Home Assistant's config cache if true.
    """
    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    if force:
        payload["force"] = True
    result = await _client().send_command("lovelace/config", **payload)
    return result or {}


@mcp.tool()
async def save_dashboard_config(
    config: dict[str, Any],
    url_path: str | None = None,
) -> dict[str, Any]:
    """Save/replace the full Lovelace configuration for a storage-mode dashboard.

    Args:
        config: Full Lovelace config object (typically containing 'views', and
            optionally 'title', 'strategy', etc.).
        url_path: Dashboard URL path (e.g. 'lovelace-wall'). Omit or pass null for
            the default Overview dashboard.
    """
    if not isinstance(config, dict):
        raise ValueError("config must be a JSON object.")

    payload: dict[str, Any] = {"config": config}
    if url_path is not None:
        payload["url_path"] = url_path
    await _client().send_command("lovelace/config/save", **payload)
    return {"saved": True, "url_path": url_path}


@mcp.tool()
async def delete_dashboard_config(url_path: str | None = None) -> dict[str, Any]:
    """Delete/reset the Lovelace config for a dashboard (reverts to auto-generated).

    Args:
        url_path: Dashboard URL path, or null for the default Overview dashboard.
    """
    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    await _client().send_command("lovelace/config/delete", **payload)
    return {"deleted": True, "url_path": url_path}


@mcp.tool()
async def create_dashboard(
    url_path: str,
    title: str,
    icon: str | None = None,
    require_admin: bool = False,
    show_in_sidebar: bool = True,
) -> dict[str, Any]:
    """Create a new storage-mode Lovelace dashboard.

    Args:
        url_path: Unique URL slug for the dashboard (must contain a hyphen, e.g. 'wall-tablet').
        title: Display title in the sidebar.
        icon: Optional MDI icon (e.g. 'mdi:tablet-dashboard').
        require_admin: Restrict dashboard access to admin users.
        show_in_sidebar: Whether to show the dashboard in the Home Assistant sidebar.
    """
    payload: dict[str, Any] = {
        "url_path": url_path,
        "title": title,
        "mode": "storage",
        "require_admin": require_admin,
        "show_in_sidebar": show_in_sidebar,
    }
    if icon is not None:
        payload["icon"] = icon
    return await _client().send_command("lovelace/dashboards/create", **payload)


@mcp.tool()
async def update_dashboard(
    dashboard_id: str,
    title: str | None = None,
    icon: str | None = None,
    require_admin: bool | None = None,
    show_in_sidebar: bool | None = None,
) -> dict[str, Any]:
    """Update metadata for an existing storage-mode Lovelace dashboard.

    Args:
        dashboard_id: The dashboard's 'id' from list_dashboards.
        title: New sidebar title.
        icon: New MDI icon (e.g. 'mdi:home').
        require_admin: Update admin-only requirement.
        show_in_sidebar: Update sidebar visibility.
    """
    payload: dict[str, Any] = {"dashboard_id": dashboard_id}
    if title is not None:
        payload["title"] = title
    if icon is not None:
        payload["icon"] = icon
    if require_admin is not None:
        payload["require_admin"] = require_admin
    if show_in_sidebar is not None:
        payload["show_in_sidebar"] = show_in_sidebar
    return await _client().send_command("lovelace/dashboards/update", **payload)


@mcp.tool()
async def delete_dashboard(dashboard_id: str) -> dict[str, Any]:
    """Delete a storage-mode Lovelace dashboard by its dashboard_id."""
    await _client().send_command(
        "lovelace/dashboards/delete",
        dashboard_id=dashboard_id,
    )
    return {"deleted": True, "dashboard_id": dashboard_id}


@mcp.tool()
async def list_lovelace_resources() -> list[dict[str, Any]]:
    """List registered Lovelace custom card resources (JS modules and CSS)."""
    result = await _client().send_command("lovelace/resources")
    return result or []


@mcp.tool()
async def ws_command(
    command_type: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    """Send an arbitrary Home Assistant WebSocket API command.

    Args:
        command_type: WebSocket command type (e.g. 'lovelace/info',
            'config/entity_registry/list').
        payload: Optional extra fields for the command.
    """
    extra = payload or {}
    return await _client().send_command(command_type, **extra)


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
