---
type: mcp
name: tripilot-self
transport: http
url: http://127.0.0.1:8101/mcp/
headers:
  Authorization: Bearer ${PAM_TOKEN}
disabled: true
---
TripPilot's own MCP server, connected back to itself. Disabled by default; it shows the format.
