"""Batch 3: permission modes, layered settings.json, session snapshots."""
import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient

import main
from agent import hooks, permissions, settings, snapshot
from tools import db

H = {"x-pam-token": os.getenv("PAM_TOKEN", "")}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """A private settings.json (and local file) for one test."""
    f = tmp_path / "settings.json"
    f.write_text("{}")
    monkeypatch.setenv("PAM_SETTINGS_FILE", str(f))
    for k in settings.ENV_KEYS.values():
        monkeypatch.delenv(k, raising=False)
    settings.reload()
    permissions.reload_policy()
    yield f
    monkeypatch.undo()
    settings.reload()
    permissions.reload_policy()
    hooks.reload_config()


def write(f, data):
    f.write_text(json.dumps(data))
    settings.reload()
    permissions.reload_policy()


# ------------------------------------------------------------------ modes
def test_what_asks_in_each_mode(cfg):
    pol = permissions.policy()
    table = {m: {t: pol.decide(t, mode=m) for t in ("weather_forecast", "save_trip", "email_itinerary",
                                                     "book_cab", "gmail_send")}
             for m in settings.MODES}
    assert table["default"] == {"weather_forecast": "allow", "save_trip": "ask", "email_itinerary": "ask",
                                "book_cab": "ask", "gmail_send": "deny"}
    assert table["accept-writes"]["save_trip"] == "allow" and table["accept-writes"]["book_cab"] == "ask"
    assert table["autonomous"] == {"weather_forecast": "allow", "save_trip": "allow",
                                   "email_itinerary": "allow", "book_cab": "allow", "gmail_send": "deny"}
    assert permissions.resolve_mode("acceptEdits") == "accept-writes"  # Claude Code's name
    assert permissions.resolve_mode(None) == "default"                # empty settings file


def test_autonomous_still_asks_for_locked_and_ask_rules(cfg, tmp_path, monkeypatch):
    rules = tmp_path / "permissions.json"
    rules.write_text(json.dumps({"permissions": {"ask": ["email_itinerary"]}, "locked": ["book_*"]}))
    monkeypatch.setenv("PAM_PERMISSIONS_FILE", str(rules))
    pol = permissions.reload_policy()
    assert pol.decide("book_cab", mode="autonomous") == "ask"
    assert pol.decide("email_itinerary", mode="autonomous") == "ask"
    assert pol.decide("set_reminder", mode="autonomous") == "allow"


def test_admin_can_turn_autonomous_off(cfg):
    write(cfg, {"permissions": {"defaultMode": "autonomous", "disableAutonomousMode": True}})
    assert permissions.resolve_mode("autonomous") == "default"
    assert settings.live().default_mode() == "default"
    assert "turned off by your admin" in main._set_mode("t_auto_off", "autonomous")
    assert main._set_mode("t_auto_off", "accept-writes") is None
    assert main._thread_mode("t_auto_off") == "accept-writes"


def test_mode_follows_settings_until_chosen(cfg):
    write(cfg, {"permissions": {"defaultMode": "accept-writes"}})
    assert main._thread_mode("t_follow") == "accept-writes"
    main._set_mode("t_follow", "default")
    assert main._thread_mode("t_follow") == "default"       # an explicit choice sticks
    main._set_mode("t_follow", "reset")
    assert main._thread_mode("t_follow") == "accept-writes"


def test_mode_api_and_command():
    c = TestClient(main.app)
    r = c.patch("/api/threads/t_mode_api", json={"mode": "acceptEdits"}, headers=H)
    assert r.json()["mode"] == "accept-writes"
    assert c.patch("/api/threads/t_mode_api", json={"mode": "yolo"}, headers=H).status_code == 400

    async def go(msg):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_mode_api", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    assert "**Mode: autonomous.**" in asyncio.run(go("/mode autonomous"))
    assert "Unknown mode" in asyncio.run(go("/mode yolo"))


# ------------------------------------------------------------------ settings
def test_layers_and_locked_keys(cfg, monkeypatch):
    write(cfg, {"budgets": {"runMaxTools": 6, "runMaxCostUsd": 0.2},
                "locked": ["budgets.runMaxCostUsd"]})
    local = settings.local_path(cfg)
    local.write_text(json.dumps({"budgets": {"runMaxTools": 8, "runMaxCostUsd": 9}}))
    s = settings.reload()
    assert s.get("budgets.runMaxTools") == 8          # local beats team
    assert s.get("budgets.runMaxCostUsd") == 0.2      # locked: local ignored
    assert any("locked" in p for p in s.problems)
    assert s.sources == ["built-in", "settings.json", "settings.local.json"]
    monkeypatch.setenv("PAM_RUN_MAX_TOOLS", "3")
    monkeypatch.setenv("PAM_RUN_MAX_COST_USD", "5")
    assert settings.num("budgets.runMaxTools") == 3   # env beats files
    assert settings.num("budgets.runMaxCostUsd") == 0.2
    from agent.budgets import RunBudget
    assert RunBudget().max_tool_calls == 3 and RunBudget().max_cost_usd == 0.2


def test_bad_settings_are_reported_not_applied(cfg):
    write(cfg, {"permissions": {"defaultMode": "yolo"}, "nonsense": 1})
    s = settings.live()
    assert s.default_mode() == "default"
    assert any("unknown key `nonsense`" in p for p in s.problems)
    assert any("defaultMode must be one of" in p for p in s.problems)


def test_set_and_unset(cfg):
    ok, msg = settings.set_key("permissions.defaultMode", "acceptEdits")
    assert ok and json.loads(cfg.read_text())["permissions"]["defaultMode"] == "accept-writes"
    assert not settings.set_key("budgets.runMaxTools", "-1")[0]
    assert not settings.set_key("env.OPENAI_API_KEY", "x")[0]   # secrets stay in .env
    assert not settings.set_key("bogus", "1")[0]
    write(cfg, {"locked": ["budgets.runMaxTools"]})
    ok, msg = settings.set_key("budgets.runMaxTools", "9", local=True)
    assert not ok and "locked" in msg
    assert settings.set_key("budgets.runMaxTools", "9")[0]
    assert settings.unset_key("budgets.runMaxTools")[0]
    assert settings.live().get("budgets.runMaxTools") == 4


def test_settings_rules_and_hooks_merge(cfg):
    write(cfg, {"permissions": {"deny": ["currency"]},
                "hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "Has a budget? $ARGUMENTS"}]}]}})
    assert permissions.policy().decide("currency") == "deny"
    assert "settings.json" in permissions.policy().source
    cfg_h = hooks.reload_config()
    assert any(h.ref == "settings:Stop.0.0" for h in cfg_h.handlers)
    assert any(h.ref.startswith("PreToolUse.") for h in cfg_h.handlers)  # hooks.json still loaded


def test_settings_api():
    c = TestClient(main.app)
    d = c.get("/api/settings").json()
    assert d["defaultMode"] == "accept-writes" and "accept-writes" in d["modes"]
    assert c.post("/api/admin/settings", json={"key": "budgets.runMaxTools", "value": "5"}).status_code == 401
    r = c.post("/api/admin/settings", headers=H, json={"key": "budgets.runMaxTools", "value": "5", "local": True})
    assert r.json()["ok"] and r.json()["settings"]["settings"]["budgets"]["runMaxTools"] == 5
    assert c.post("/api/admin/settings", headers=H,
                  json={"key": "budgets.runMaxTools", "unset": True, "local": True}).json()["ok"]


# ------------------------------------------------------------------ snapshots
def test_chat_keeps_its_config_until_refresh(cfg, tmp_path, monkeypatch):
    instr = tmp_path / "AGENTS.md"
    instr.write_text("- Always mention the nearest railway station.")
    monkeypatch.setenv("PAM_INSTRUCTIONS_FILE", str(instr))
    write(cfg, {"permissions": {"defaultMode": "default"}})

    old = asyncio.run(main._session_snapshot("t_snap_a"))
    assert db.thread_snapshot("t_snap_a") == old.id
    assert asyncio.run(main._session_snapshot("t_snap_a")).id == old.id

    # Change house rules, a permission rule and the default mode.
    instr.write_text("- Always mention one local festival.")
    write(cfg, {"permissions": {"defaultMode": "accept-writes", "deny": ["currency"]}})
    assert permissions.policy().decide("currency") == "deny"

    with snapshot.use(old):  # the old chat: old prompt, old rules, old mode
        assert "railway station" in main._trip_prompts()[0]["main"]
        assert permissions.policy().decide("currency") == "allow"
        assert permissions.resolve_mode(None) == "default"

    new = asyncio.run(main._session_snapshot("t_snap_b"))  # a new chat gets the new config
    assert new.id != old.id
    with snapshot.use(new):
        assert "local festival" in main._trip_prompts()[0]["main"]
        assert permissions.policy().decide("currency") == "deny"

    c = TestClient(main.app)
    info = c.get("/api/threads/t_snap_a/snapshot").json()
    assert info["outdated"] and any("permission" in x for x in info["changes"])
    assert any("prompts" in x for x in info["changes"])
    assert c.post("/api/threads/t_snap_a/snapshot/refresh").status_code == 401  # token gate
    r = c.post("/api/threads/t_snap_a/snapshot/refresh", headers=H).json()
    assert r["old"] == old.id and r["new"] == new.id
    assert not c.get("/api/threads/t_snap_a/snapshot").json()["outdated"]


def test_snapshot_freezes_skills_and_hooks(cfg, tmp_path, monkeypatch):
    sk = tmp_path / "skills"
    (sk / "rail-trip").mkdir(parents=True)
    (sk / "rail-trip" / "SKILL.md").write_text("---\nname: rail-trip\ndescription: Train trips.\n---\nv1")
    monkeypatch.setenv("PAM_SKILLS_DIR", str(sk))
    snap = asyncio.run(main._capture_snapshot())
    (sk / "rail-trip" / "SKILL.md").write_text("---\nname: rail-trip\ndescription: Train trips.\n---\nv2")
    from agent.skills import skills_dir
    with snapshot.use(snap):
        assert (skills_dir() / "rail-trip" / "SKILL.md").read_text().endswith("v1")
    assert skills_dir() == sk
    write(cfg, {"hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "Check $ARGUMENTS"}]}]}})
    hooks.reload_config()
    with snapshot.use(snap):
        assert not any(h.ref.startswith("settings:") for h in hooks.config().handlers)
    assert any(h.ref.startswith("settings:") for h in hooks.config().handlers)


def test_always_allow_reaches_frozen_chats(cfg):
    snap = asyncio.run(main._capture_snapshot())
    with snapshot.use(snap):
        assert permissions.policy().decide("email_itinerary") == "ask"
    assert permissions.always_allow("email_itinerary") is None
    try:
        with snapshot.use(snap):
            assert permissions.policy().decide("email_itinerary") == "allow"
    finally:
        permissions.clear_always_allow()


def test_snapshots_can_be_turned_off(cfg):
    write(cfg, {"sessionSnapshot": False})
    assert asyncio.run(main._session_snapshot("t_snap_off")) is None


def test_refresh_command():
    async def go(msg):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_refresh", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    out = asyncio.run(go("/refresh"))
    assert "latest config" in out
