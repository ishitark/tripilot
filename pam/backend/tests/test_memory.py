"""Long-term memory (agent/memory.py): hygiene, tool, commands, API, per-run injection."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import main
from agent import memory as mem


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_MEMORY_DIR", str(tmp_path))
    return mem.store()


def test_add_dedupes_rewords_and_masks(m):
    assert m.add("I'm vegetarian")["status"] == "added"
    assert m.add("i'm  vegetarian!")["status"] == "duplicate"
    r = m.add("Home city is Pune")
    assert r["status"] == "added"
    assert m.add("Home city is Pune, India")["status"] == "updated"
    assert [f["text"] for f in m.list()] == ["I'm vegetarian", "Home city is Pune, India"]
    r = m.add("My card is 4111 1111 1111 1111")
    assert "4111" not in r["fact"]["text"]
    assert m.add("   ")["status"] == "empty"


def test_forget_update_purge_export(m):
    a = m.add("Prefers window seats")["fact"]
    m.add("Travels with two kids")
    assert m.update(a["id"], "Prefers aisle seats")["text"] == "Prefers aisle seats"
    assert [f["text"] for f in m.forget("kids")] == ["Travels with two kids"]
    assert "Prefers aisle seats" in m.export_markdown()
    assert m.forget(a["id"]) and m.list() == []
    m.add("x fact")
    assert m.purge() == 1 and m.list() == []


def test_expired_facts_dropped(m, monkeypatch):
    m.add("Old preference")
    data = json.loads(m.path.read_text())
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    data["facts"][0]["saved"] = data["facts"][0]["updated"] = old
    m.path.write_text(json.dumps(data))
    assert m.list() == []
    monkeypatch.setenv("PAM_MEMORY_TTL_DAYS", "0")  # 0 = keep forever
    assert len(m.list()) == 1


def test_remember_tool(m):
    tool = mem.make_remember_tool()
    assert tool.invoke({"fact": "Vegetarian"}).startswith("Saved to memory")
    assert tool.invoke({"fact": "vegetarian"}).startswith("Already remembered")


def test_facts_reach_each_run_and_forget_takes_effect(m):
    m.add("Vegetarian")
    assert "What I remember about you: Vegetarian." in main._with_date("plan Goa")
    m.forget("vegetarian")
    assert "remember" not in main._with_date("plan Goa")
    assert main._DATE_TAG_RE.sub("", main._with_date("plan Goa")) == "plan Goa"  # still stripped from history


def test_memory_commands(m):
    async def go(msg):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_mem_cmd", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    assert "don't remember anything" in asyncio.run(go("/memory"))
    assert asyncio.run(go("/remember I'm vegetarian")) == "Remembered: I'm vegetarian"
    assert "I'm vegetarian" in asyncio.run(go("/memory"))
    assert asyncio.run(go("/forget vegetarian")).startswith("Forgot: I'm vegetarian")
    m.add("a")
    assert asyncio.run(go("/forget everything")) == "Forgot everything (1 facts)."


def test_memory_api(m):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    h = {"x-pam-token": os.getenv("PAM_TOKEN", "")}
    assert c.post("/api/memory", json={"text": "Loves forts"}).status_code == 401  # token gate
    fid = c.post("/api/memory", json={"text": "Loves forts"}, headers=h).json()["fact"]["id"]
    assert c.get("/api/memory").json()["facts"][0]["text"] == "Loves forts"
    assert c.put(f"/api/memory/{fid}", json={"text": "Loves forts and museums"}, headers=h).json()["ok"]
    assert "forts and museums" in c.get("/api/memory/export").text
    assert c.delete(f"/api/memory/{fid}", headers=h).json() == {"ok": True}
    c.post("/api/memory", json={"text": "x"}, headers=h)
    assert c.delete("/api/memory", headers=h).json()["deleted"] == 1
