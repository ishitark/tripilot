"""Hosted public-demo behaviour (DEMO_MODE). Unit tests on demo.py plus one subprocess that
boots main.py in demo mode against an empty data dir (middleware is wired at import time)."""
import asyncio
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import demo

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_TOKEN", "s3cret")
    monkeypatch.setattr(demo, "LIMITER", demo.RateLimiter())
    monkeypatch.setattr(demo, "DAILY", demo.DailyCap())


def chk(method="GET", path="/api/trips", token="s3cret", ip="1.1.1.1", query=None):
    return demo.check(method, path, {"x-demo-token": token} if token else {}, query or {}, ip)


def test_token_required_but_health_open():
    assert chk(token=None)[0] == 401
    assert chk(token="nope")[0] == 401
    assert chk() is None
    assert chk(path="/api/health", token=None) is None
    assert chk(method="OPTIONS", token=None) is None


def test_no_token_configured_denies_everything(monkeypatch):
    monkeypatch.delenv("DEMO_ACCESS_TOKEN")
    assert chk(token="")[0] == 401
    assert chk(token="anything")[0] == 401


def test_query_token_only_for_file_links():
    assert chk(path="/api/exports/x.pdf", token=None, query={"demo_token": "s3cret"}) is None
    assert chk(path="/api/trips", token=None, query={"demo_token": "s3cret"})[0] == 401


def test_admin_memory_upload_mcp_closed():
    for p in ("/api/admin/settings", "/api/memory", "/api/upload", "/mcp/", "/api/schedules"):
        assert chk(method="POST", path=p)[0] == 403, p


def test_per_ip_rate_limit(monkeypatch):
    monkeypatch.setenv("DEMO_RATE_PER_MIN", "3")
    assert [chk() for _ in range(3)] == [None] * 3
    assert chk()[0] == 429
    assert chk(ip="2.2.2.2") is None  # other IPs unaffected


def test_run_rate_limit(monkeypatch):
    monkeypatch.setenv("DEMO_RUN_RATE_PER_HOUR", "2")
    assert chk("POST", "/api/chat") is None
    assert chk("POST", "/api/chat/resume") is None
    assert chk("POST", "/api/chat")[0] == 429


def test_daily_run_cap(monkeypatch):
    monkeypatch.setenv("DEMO_DAILY_MAX_RUNS", "2")
    monkeypatch.setenv("DEMO_RUN_RATE_PER_HOUR", "0")
    assert chk("POST", "/api/chat", ip="a") is None
    assert chk("POST", "/api/chat", ip="b") is None
    assert chk("POST", "/api/chat", ip="c")[0] == 429  # global, across IPs
    assert chk("GET", "/api/trips", ip="c") is None   # reads still work


def test_daily_token_and_cost_cap(monkeypatch):
    monkeypatch.setenv("DEMO_ENV_UNUSED", "1")
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("DEMO_DAILY_MAX_TOKENS", "1000")
    monkeypatch.setenv("DEMO_DAILY_MAX_COST_USD", "0.5")
    demo.record_usage(600)
    assert chk("POST", "/api/chat") is None
    demo.record_usage(500)
    assert chk("POST", "/api/chat")[0] == 429
    monkeypatch.setenv("DEMO_DAILY_MAX_TOKENS", "0")
    assert chk("POST", "/api/chat") is None
    demo.record_usage(0, 0.6)
    assert chk("POST", "/api/chat")[0] == 429


def test_daily_cap_resets_next_day(monkeypatch):
    monkeypatch.setenv("DEMO_DAILY_MAX_RUNS", "1")
    demo.DAILY.add_run()
    assert demo.DAILY.exceeded() == "runs"
    demo.DAILY.day = "1999-01-01"
    assert demo.DAILY.exceeded() is None


def test_client_ip_uses_forwarded_for():
    class R:
        headers = {"x-forwarded-for": "9.9.9.9, 10.0.0.1"}
        client = None
    assert demo.client_ip(R()) == "9.9.9.9"


def test_simulated_email_and_smtp_blocked(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("GMAIL_USER", "u@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    import smtplib

    def boom(*a, **k):
        raise AssertionError("SMTP must not be used in demo mode")
    monkeypatch.setattr(smtplib, "SMTP_SSL", boom)
    from tools import actions
    out = actions._smtp_send("a@b.com", "hi", "body")
    assert out.startswith("SIMULATED email")


def test_keepalive_emits_comments_and_forwards_events():
    async def slow():
        yield "data: 1\n\n"
        await asyncio.sleep(0.35)
        yield "data: 2\n\n"

    async def run():
        return [x async for x in demo.with_keepalive(slow(), interval=0.1)]
    out = asyncio.run(run())
    assert out[0] == "data: 1\n\n" and out[-1] == "data: 2\n\n"
    assert ": keepalive\n\n" in out


def test_keepalive_closes_inner_generator_on_disconnect():
    closed = []

    async def inner():
        try:
            yield "data: 1\n\n"
            await asyncio.sleep(60)
        finally:
            closed.append(True)

    async def run():
        g = demo.with_keepalive(inner(), interval=0.05)
        await g.__anext__()
        await g.__anext__()  # keepalive
        await g.aclose()
    asyncio.run(run())
    assert closed == [True]


def test_boot_in_demo_mode_on_empty_dir(tmp_path):
    """Real app wiring: CORS allow-list, token gate, open health, SSE headers, empty data dir."""
    script = textwrap.dedent(f"""
        import json, sys
        sys.path.insert(0, {str(BACKEND)!r})
        import main
        from tools import db
        from pathlib import Path
        db.DB_PATH = Path({str(tmp_path / 'trips.db')!r}); db.init_db(db.DB_PATH)
        from fastapi.testclient import TestClient
        c = TestClient(main.app)
        H = {{"X-Demo-Token": "tok"}}
        o = {{}}
        o["health"] = c.get("/api/health").status_code
        o["no_token"] = c.get("/api/trips").status_code
        o["with_token"] = c.get("/api/trips", headers=H).status_code
        o["post_no_token"] = c.post("/api/chat", json={{"message": "x", "thread_id": "t"}}).status_code
        o["admin"] = c.get("/api/admin/doctor", headers=H).status_code
        o["cors_ok"] = c.options("/api/chat", headers={{"Origin": "https://app.example.com",
            "Access-Control-Request-Method": "POST"}}).headers.get("access-control-allow-origin")
        o["cors_bad"] = c.options("/api/chat", headers={{"Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST"}}).headers.get("access-control-allow-origin")
        r401 = c.get("/api/trips", headers={{"Origin": "https://app.example.com"}})
        o["cors_on_401"] = r401.headers.get("access-control-allow-origin")
        print("RESULT" + json.dumps(o))
    """)
    env = dict(os.environ, DEMO_MODE="1", DEMO_ACCESS_TOKEN="tok", DEMO_FRONTEND_ORIGIN="https://app.example.com",
               PAM_TOKEN="private")
    p = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=180,
                       cwd=str(tmp_path))
    line = [l for l in p.stdout.splitlines() if l.startswith("RESULT")]
    assert line, p.stdout[-800:] + p.stderr[-1500:]
    o = json.loads(line[0][6:])
    assert o["health"] == 200
    assert o["no_token"] == 401 and o["post_no_token"] == 401
    assert o["with_token"] == 200
    assert o["admin"] == 403
    assert o["cors_ok"] == "https://app.example.com"
    assert o["cors_bad"] is None
    assert o["cors_on_401"] == "https://app.example.com"
