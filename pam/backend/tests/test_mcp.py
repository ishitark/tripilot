"""MCP: TripPilot's own server at /mcp/, and the client loading it back through mcp.json."""
import asyncio
import json
import os
import urllib.error
import urllib.request

import main
from agent import guardrails, mcp_bridge as mb, permissions


def _post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json, text/event-stream")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.read().decode()


def test_server_needs_token(api):
    try:
        _post(f"{api}/mcp/", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert False, "expected 401"
    except urllib.error.HTTPError as e:
        assert e.code == 401


def test_config_problems(monkeypatch):
    monkeypatch.delenv("NOPE_TOKEN", raising=False)
    monkeypatch.setenv("MAPS_TOKEN", "abc")
    conns, probs = mb.parse_config({"mcpServers": {
        "maps": {"type": "http", "url": "https://maps.example/mcp", "headers": {"Authorization": "Bearer ${MAPS_TOKEN}"}},
        "local": {"command": "npx", "args": ["some-server"]},
        "secret": {"url": "https://x/mcp", "headers": {"k": "${NOPE_TOKEN}"}},
        "bad url": {"url": "https://x"},
        "ftp": {"type": "http", "url": "ftp://x"},
        "off": {"url": "https://x", "disabled": True}}})
    assert conns == {"maps": {"transport": "streamable_http", "url": "https://maps.example/mcp",
                              "headers": {"Authorization": "Bearer abc"}}}
    text = "\n".join(probs)
    for frag in ("stdio servers aren't loaded", "NOPE_TOKEN", "server name `bad url`", "http(s) `url`"):
        assert frag in text


def test_client_loads_and_governs_tripPilot_server(api, tmp_path, monkeypatch):
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"self": {
        "type": "http", "url": f"{api}/mcp/", "headers": {"Authorization": "Bearer ${PAM_TOKEN}"}},
        "down": {"type": "http", "url": "http://127.0.0.1:9/mcp/"}}}))
    tiers, untrusted = dict(permissions.RISK_TIERS), set()

    async def go():
        tools, status = await mb.load_tools(tiers, untrusted, cfg)
        by = {t.name: t for t in tools}
        items = json.dumps([{"category": "stay", "amount": 6000}, {"category": "food", "amount": 3000}])
        out = await by["mcp__self__budget_calc"].ainvoke({"items": items, "budget": 10000})
        return by, status, out
    by, status, out = asyncio.run(go())
    assert status["servers"]["self"].startswith("ok") and status["servers"]["down"].startswith("unavailable")
    assert "mcp__self__weather_forecast" in by
    assert not any(n.endswith(("email_itinerary", "book_hotel", "book_cab", "set_reminder", "gmail_send"))
                   for n in by)  # actions not exposed by default
    assert tiers["mcp__self__weather_forecast"] == "read"
    assert tiers["mcp__self__save_trip"] == "external_send"  # not read-only → asks
    assert "mcp__self__weather_forecast" in untrusted
    assert "9000" in str(out)


def test_status_endpoint_and_command():
    from fastapi.testclient import TestClient
    d = TestClient(main.app).get("/api/mcp").json()
    assert "weather_forecast" in d["server"]["tools"] and "email_itinerary" not in d["server"]["tools"]
    assert d["client"]["servers"] == {}

    async def go():
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events("/mcp", "t_mcp_cmd", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    text = asyncio.run(go())
    assert "TripPilot as an MCP server" in text and "none configured" in text


def test_output_cap():
    long = "x" * 9000
    assert mb._cap(long, 100).endswith("[output cut at 100 characters]")
    assert mb._cap([{"type": "text", "text": long}], 50)[0]["text"].endswith("50 characters]")
