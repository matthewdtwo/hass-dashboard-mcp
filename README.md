# Home Assistant Dashboard MCP

Local MCP server that connects to Home Assistant's WebSocket API (`/api/websocket`) to list, inspect, create, update, and delete Lovelace dashboards and their configurations.

## Configuration

Set environment variables:
- `HASS_URL`: Base URL of your Home Assistant instance (e.g. `https://homeassistant.example.com`)
- `HASS_TOKEN`: Long-lived access token

## Running

```bash
uv run --directory /path/to/hass-dashboard-mcp hass-dashboard-mcp
```
