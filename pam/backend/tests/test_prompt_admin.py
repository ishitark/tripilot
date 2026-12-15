"""Viewing and editing the system prompts and AGENTS.md (agent/admin.py, /api/admin/prompts|instructions)."""
import os
from types import SimpleNamespace

from fastapi.testclient import TestClient

import main
from agent import admin, guardrails

H = {"x-pam-token": os.getenv("PAM_TOKEN", "")}
NEW_MAIN = "You are TripPilot, a friendly travel planner for India. Always plan with real dates and budgets."


def test_list_and_full_prompt():
    c = TestClient(main.app)
    d = c.get("/api/admin/prompts").json()
    assert set(d["prompts"]) == {"main", "researcher", "logistics", "booking"}
    assert d["prompts"]["main"]["source"] in ("built-in", "langfuse")
    full = c.get("/api/admin/prompts/main", params={"full": 1}).json()
    assert guardrails.UNTRUSTED_RULE in full["text"] and "HOUSE RULES (AGENTS.md)" in full["text"]
    assert c.get("/api/admin/prompts/nope").status_code == 404


def test_local_override_wins_and_keeps_safety_rules():
    c = TestClient(main.app)
    r = c.put("/api/admin/prompts/main", json={"text": NEW_MAIN, "local": True}, headers=H)
    assert r.json()["ok"] and r.json()["where"] == "local"
    d = c.get("/api/admin/prompts").json()["prompts"]["main"]
    assert d["source"] == "local override" and d["text"] == NEW_MAIN
    texts, versions = main._trip_prompts()
    assert texts["main"].startswith(NEW_MAIN) and guardrails.UNTRUSTED_RULE in texts["main"]
    assert versions["trip-planner-main"] == "local"
    assert c.delete("/api/admin/prompts/main", headers=H).json()["ok"]
    assert c.get("/api/admin/prompts").json()["prompts"]["main"]["source"] != "local override"
    assert c.delete("/api/admin/prompts/main", headers=H).status_code == 404


def test_validation():
    assert not admin.save_prompt("main", "too short")[0]
    assert not admin.save_prompt("nope", NEW_MAIN)[0]
    assert TestClient(main.app).put("/api/admin/prompts/main", json={"text": NEW_MAIN}).status_code == 401


def test_publish_to_langfuse_creates_production_version():
    calls = []

    class FakeLF:
        def create_prompt(self, **kw):
            calls.append(kw)
            return SimpleNamespace(version=7)
    ok, msg, d = admin.save_prompt("researcher", NEW_MAIN, FakeLF())
    assert ok and d == {"where": "langfuse", "version": 7} and "version 7" in msg
    assert calls[0]["name"] == "destination-researcher" and calls[0]["labels"] == ["production"]

    class Broken:
        def create_prompt(self, **kw):
            raise RuntimeError("401 bad key")
    ok, msg, _ = admin.save_prompt("researcher", NEW_MAIN, Broken())
    assert not ok and "401" in msg


def test_instructions_edit_reaches_prompt():
    c = TestClient(main.app)
    before = c.get("/api/admin/instructions").json()["text"]
    assert "TripPilot instructions" in before
    rule = "- Always suggest one vegetarian food spot per day."
    assert c.put("/api/admin/instructions", json={"text": before + "\n" + rule}, headers=H).json()["ok"]
    assert rule in main._trip_prompts()[0]["main"]
    c.put("/api/admin/instructions", json={"text": before}, headers=H)
    assert rule not in main._trip_prompts()[0]["main"]
