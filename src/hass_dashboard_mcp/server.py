"""MCP server exposing Home Assistant Lovelace dashboard management tools."""

from __future__ import annotations

import base64
import difflib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import jsonpatch
import jsonpointer
from mcp.server.mcpserver import MCPServer

from .client import HassClient

mcp = MCPServer("hass-dashboard-mcp")

MAX_INLINE_BYTES = 400_000


def _client() -> HassClient:
    return HassClient()


def _allow_local_files() -> bool:
    """Return False when running as a remote HTTP service with local filesystem disabled."""
    raw = os.environ.get("HASS_MCP_ALLOW_LOCAL_FILES", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _guard_large_result(result: Any, max_bytes: int = MAX_INLINE_BYTES) -> Any:
    """Spill oversized JSON results to a temp file in stdio mode to avoid frame errors."""
    if result is None or not _allow_local_files():
        return result
    encoded = json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return result

    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix="hass_dashboard_mcp_",
        suffix=".json",
        delete=False,
    ) as tmp:
        tmp.write(encoded)
        file_path = tmp.name

    return {
        "truncated": True,
        "size_bytes": len(encoded),
        "file_path": file_path,
        "note": "Response exceeded stdio frame limit and was written to file_path.",
    }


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
    return _guard_large_result(result or {})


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
async def save_dashboard_config_from_file(
    file_path: str,
    url_path: str | None = None,
) -> dict[str, Any]:
    """Save/replace a dashboard's Lovelace config by reading JSON from a local file.

    Available only in local stdio mode (when HASS_MCP_ALLOW_LOCAL_FILES is true).
    Over HTTP, use save_dashboard_config, save_dashboard_view, or POST /api/dashboards/config.

    Args:
        file_path: Path to a local JSON file containing the full Lovelace config object.
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
    """
    if not _allow_local_files():
        raise PermissionError(
            "Local file reads are disabled in remote HTTP mode. "
            "Use save_dashboard_config, save_dashboard_view, or POST /api/dashboards/config."
        )
    resolved = Path(file_path).expanduser().resolve()
    config = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("JSON file must contain a top-level object.")

    payload: dict[str, Any] = {"config": config}
    if url_path is not None:
        payload["url_path"] = url_path
    await _client().send_command("lovelace/config/save", **payload)
    return {"saved": True, "url_path": url_path, "file_path": str(resolved)}


@mcp.tool()
async def list_dashboard_views(
    url_path: str | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Return lightweight metadata for each view in a dashboard without full card configs.

    Args:
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
        force: Bypass Home Assistant's config cache if true.
    """
    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    if force:
        payload["force"] = True
    config = await _client().send_command("lovelace/config", **payload) or {}
    views = config.get("views") or []
    summary: list[dict[str, Any]] = []
    for idx, view in enumerate(views):
        if not isinstance(view, dict):
            continue
        sections = view.get("sections") or []
        cards = view.get("cards") or []
        entry: dict[str, Any] = {
            "index": idx,
            "title": view.get("title"),
            "path": view.get("path"),
            "type": view.get("type"),
            "icon": view.get("icon"),
            "card_count": len(cards),
            "section_count": len(sections),
        }
        summary.append(entry)
    return summary


@mcp.tool()
async def get_dashboard_view(
    view_index: int,
    url_path: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch a single view object from a dashboard by zero-based index.

    Args:
        view_index: Zero-based index of the view in config['views'].
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
        force: Bypass Home Assistant's config cache if true.
    """
    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    if force:
        payload["force"] = True
    config = await _client().send_command("lovelace/config", **payload) or {}
    views = list(config.get("views") or [])
    if view_index < 0 or view_index >= len(views):
        raise IndexError(f"view_index {view_index} out of range (0..{len(views) - 1}).")
    return views[view_index]


@mcp.tool()
async def save_dashboard_view(
    view_index: int,
    view: dict[str, Any],
    url_path: str | None = None,
) -> dict[str, Any]:
    """Update a single view in a storage-mode dashboard without resending other views.

    Args:
        view_index: Zero-based index of the view to replace in config['views'].
        view: Full Lovelace view object.
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
    """
    if not isinstance(view, dict):
        raise ValueError("view must be a JSON object.")

    client = _client()
    get_payload: dict[str, Any] = {}
    if url_path is not None:
        get_payload["url_path"] = url_path
    config = await client.send_command("lovelace/config", **get_payload) or {}
    views = list(config.get("views") or [])
    if view_index < 0 or view_index >= len(views):
        raise IndexError(f"view_index {view_index} out of range (0..{len(views) - 1}).")

    views[view_index] = view
    config["views"] = views

    save_payload: dict[str, Any] = {"config": config}
    if url_path is not None:
        save_payload["url_path"] = url_path
    await client.send_command("lovelace/config/save", **save_payload)
    return {"saved": True, "url_path": url_path, "view_index": view_index}


def _escape_pointer(token: str | int) -> str:
    return str(token).replace("~", "~0").replace("/", "~1")


def _join_pointer(base: str, token: str | int) -> str:
    return f"{base}/{_escape_pointer(token)}"


def _summarize_card(card: Any, pointer: str, depth: int, max_depth: int) -> dict[str, Any]:
    if not isinstance(card, dict):
        return {"pointer": pointer, "value_type": type(card).__name__}

    node: dict[str, Any] = {"pointer": pointer, "type": card.get("type")}
    for field in ("title", "heading", "name", "primary", "entity"):
        if card.get(field) is not None:
            node[field] = card[field]
    if isinstance(card.get("entities"), list):
        node["entity_count"] = len(card["entities"])
    if isinstance(card.get("chips"), list):
        node["chip_count"] = len(card["chips"])

    if depth < max_depth:
        if isinstance(card.get("cards"), list):
            node["cards"] = [
                _summarize_card(c, _join_pointer(f"{pointer}/cards", idx), depth + 1, max_depth)
                for idx, c in enumerate(card["cards"])
            ]
        if isinstance(card.get("card"), dict):
            node["card"] = _summarize_card(card["card"], f"{pointer}/card", depth + 1, max_depth)
    else:
        if isinstance(card.get("cards"), list):
            node["card_count"] = len(card["cards"])
        if isinstance(card.get("card"), dict):
            node["has_card"] = True
    return node


def _summarize_view(view: Any, idx: int, max_depth: int) -> dict[str, Any]:
    pointer = f"/views/{idx}"
    if not isinstance(view, dict):
        return {"index": idx, "pointer": pointer, "value_type": type(view).__name__}

    entry: dict[str, Any] = {
        "index": idx,
        "pointer": pointer,
        "title": view.get("title"),
        "path": view.get("path"),
        "type": view.get("type"),
    }
    if view.get("icon") is not None:
        entry["icon"] = view["icon"]
    if isinstance(view.get("sections"), list):
        sections_out: list[dict[str, Any]] = []
        for s_idx, sec in enumerate(view["sections"]):
            s_ptr = f"{pointer}/sections/{s_idx}"
            if not isinstance(sec, dict):
                sections_out.append({"index": s_idx, "pointer": s_ptr})
                continue
            s_cards = sec.get("cards") or []
            heading = next(
                (c.get("heading") for c in s_cards if isinstance(c, dict) and c.get("type") == "heading"),
                sec.get("title"),
            )
            sec_entry: dict[str, Any] = {
                "index": s_idx,
                "pointer": s_ptr,
                "heading": heading,
                "cards": [
                    _summarize_card(c, _join_pointer(f"{s_ptr}/cards", c_idx), 1, max_depth)
                    for c_idx, c in enumerate(s_cards)
                ],
            }
            sections_out.append(sec_entry)
        entry["sections"] = sections_out
    if isinstance(view.get("cards"), list):
        entry["cards"] = [
            _summarize_card(c, _join_pointer(f"{pointer}/cards", c_idx), 1, max_depth)
            for c_idx, c in enumerate(view["cards"])
        ]
    return entry


@mcp.tool()
async def get_dashboard_outline(
    url_path: str | None = None,
    view_index: int | None = None,
    max_depth: int = 4,
    force: bool = False,
) -> dict[str, Any]:
    """Return a compact structural outline of a dashboard with RFC 6901 JSON Pointers.

    Use this instead of get_dashboard_config when you only need to locate cards or
    sections before calling get_dashboard_node or patch_dashboard_config.

    Args:
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
        view_index: Optional zero-based view index to outline only one view.
        max_depth: Maximum card nesting depth to expand (default 4).
        force: Bypass Home Assistant's config cache if true.
    """
    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    if force:
        payload["force"] = True
    config = await _client().send_command("lovelace/config", **payload) or {}
    views = list(config.get("views") or [])
    if view_index is not None:
        if view_index < 0 or view_index >= len(views):
            raise IndexError(f"view_index {view_index} out of range (0..{len(views) - 1}).")
        return {
            "url_path": url_path,
            "view": _summarize_view(views[view_index], view_index, max_depth),
        }
    return {
        "url_path": url_path,
        "title": config.get("title"),
        "views": [_summarize_view(v, i, max_depth) for i, v in enumerate(views)],
    }


@mcp.tool()
async def get_dashboard_node(
    pointer: str,
    url_path: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch a single section, card, or field from a dashboard by RFC 6901 JSON Pointer.

    Args:
        pointer: RFC 6901 JSON Pointer (e.g. '/views/0/sections/0/cards/0/cards/1',
            or '' for the root config).
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
        force: Bypass Home Assistant's config cache if true.
    """
    if pointer and not pointer.startswith("/"):
        raise ValueError("pointer must be empty '' or start with '/' (RFC 6901).")

    payload: dict[str, Any] = {}
    if url_path is not None:
        payload["url_path"] = url_path
    if force:
        payload["force"] = True
    config = await _client().send_command("lovelace/config", **payload) or {}
    try:
        value = jsonpointer.resolve_pointer(config, pointer)
    except jsonpointer.JsonPointerException as exc:
        raise KeyError(f"Pointer {pointer!r} not found: {exc}") from exc
    return _guard_large_result({"url_path": url_path, "pointer": pointer, "value": value})


@mcp.tool()
async def patch_dashboard_config(
    operations: list[dict[str, Any]],
    url_path: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Apply RFC 6902 JSON Patch operations to a storage-mode dashboard without resending the full config.

    Supports 'add', 'remove', 'replace', 'move', 'copy', and 'test' operations using
    RFC 6901 JSON Pointers (e.g. '/views/0/sections/0/cards/0/cards/1/card_mod').

    Args:
        operations: List of RFC 6902 JSON Patch operation dicts.
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
        dry_run: If true, validate and return the unified diff without saving to Home Assistant.
    """
    if not isinstance(operations, list) or not operations:
        raise ValueError("operations must be a non-empty list of RFC 6902 JSON Patch objects.")

    client = _client()
    get_payload: dict[str, Any] = {}
    if url_path is not None:
        get_payload["url_path"] = url_path
    before = await client.send_command("lovelace/config", **get_payload) or {}

    try:
        after = jsonpatch.apply_patch(before, operations, in_place=False)
    except (jsonpatch.JsonPatchException, jsonpointer.JsonPointerException) as exc:
        raise ValueError(f"JSON Patch failed: {exc}") from exc

    if not isinstance(after, dict):
        raise ValueError("Patched dashboard config must remain a top-level JSON object.")

    before_lines = json.dumps(before, indent=2, sort_keys=True, ensure_ascii=False).splitlines()
    after_lines = json.dumps(after, indent=2, sort_keys=True, ensure_ascii=False).splitlines()
    diff_lines = list(
        difflib.unified_diff(before_lines, after_lines, fromfile="before", tofile="after", lineterm="", n=2)
    )
    diff_text = "\n".join(diff_lines[:200])
    if len(diff_lines) > 200:
        diff_text += f"\n... ({len(diff_lines) - 200} more diff lines truncated)"

    if dry_run:
        return {
            "saved": False,
            "dry_run": True,
            "url_path": url_path,
            "operations_applied": len(operations),
            "diff": diff_text,
        }

    save_payload: dict[str, Any] = {"config": after}
    if url_path is not None:
        save_payload["url_path"] = url_path
    await client.send_command("lovelace/config/save", **save_payload)
    return {
        "saved": True,
        "url_path": url_path,
        "operations_applied": len(operations),
        "diff": diff_text,
    }


@mcp.tool()
async def save_dashboard_section(
    view_index: int,
    section_index: int,
    section: dict[str, Any],
    url_path: str | None = None,
) -> dict[str, Any]:
    """Update a single section in a 'sections'-type view without resending the rest of the dashboard.

    Args:
        view_index: Zero-based index of the view in config['views'].
        section_index: Zero-based index of the section in view['sections'].
        section: Full Lovelace section object (typically containing 'type' and 'cards').
        url_path: Dashboard URL path (e.g. 'dashboard-experimental'). Omit or pass null
            for the default Overview dashboard.
    """
    if not isinstance(section, dict):
        raise ValueError("section must be a JSON object.")

    client = _client()
    get_payload: dict[str, Any] = {}
    if url_path is not None:
        get_payload["url_path"] = url_path
    config = await client.send_command("lovelace/config", **get_payload) or {}
    views = list(config.get("views") or [])
    if view_index < 0 or view_index >= len(views):
        raise IndexError(f"view_index {view_index} out of range (0..{len(views) - 1}).")

    view = dict(views[view_index])
    sections = list(view.get("sections") or [])
    if section_index < 0 or section_index >= len(sections):
        raise IndexError(f"section_index {section_index} out of range (0..{len(sections) - 1}).")

    sections[section_index] = section
    view["sections"] = sections
    views[view_index] = view
    config["views"] = views

    save_payload: dict[str, Any] = {"config": config}
    if url_path is not None:
        save_payload["url_path"] = url_path
    await client.send_command("lovelace/config/save", **save_payload)
    return {
        "saved": True,
        "url_path": url_path,
        "view_index": view_index,
        "section_index": section_index,
    }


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
async def upload_image(
    file_path: str | None = None,
    data_base64: str | None = None,
    filename: str | None = None,
    content_type: str | None = None,
    image_url: str | None = None,
) -> dict[str, Any]:
    """Upload an image to Home Assistant for use as a dashboard background or card image.

    Provide exactly one source:
      - data_base64 (with filename): Works in both stdio and remote HTTP modes.
      - image_url: Server fetches the HTTP(S) URL and uploads it to Home Assistant.
      - file_path: Local stdio mode only (disabled when HASS_MCP_ALLOW_LOCAL_FILES is false).
      For large files over HTTP, you can also POST multipart form-data to /api/upload-image.
    """
    sources = [s is not None for s in (file_path, data_base64, image_url)]
    if sum(sources) != 1:
        raise ValueError("Provide exactly one of: file_path, data_base64, or image_url.")

    if file_path is not None and not _allow_local_files():
        raise PermissionError(
            "Local file reads are disabled in remote HTTP mode. "
            "Use data_base64 + filename, image_url, or POST /api/upload-image."
        )

    client = _client()
    if data_base64 is not None:
        if not filename:
            raise ValueError("filename is required when using data_base64.")
        raw_b64 = data_base64.strip()
        inferred_mime = content_type
        if raw_b64.startswith("data:") and ";base64," in raw_b64:
            header, raw_b64 = raw_b64.split(";base64,", 1)
            if not inferred_mime:
                inferred_mime = header[5:].strip() or None
        data = base64.b64decode(raw_b64, validate=True)
        return await client.upload_image_bytes(data, filename, mime_type=inferred_mime)

    if image_url is not None:
        return await client.upload_image_from_url(
            image_url,
            filename=filename,
            mime_type=content_type,
        )

    assert file_path is not None
    return await client.upload_image(file_path)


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
    result = await _client().send_command(command_type, **extra)
    return _guard_large_result(result)


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
