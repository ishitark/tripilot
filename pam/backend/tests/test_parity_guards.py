"""Batch 2: always-allow grants, loop detection, circuit breaker."""
import asyncio
import json
import shutil
from types import SimpleNamespace

import main
from agent import permissions as perms
from agent import reliability as rel


def _policy_copy(tmp_path, monkeypatch, data=None):
    f = tmp_path / "permissions.json"
    if data is None:
        shutil.copy(perms.default_path(), f)
    else:
        f.write_text(json.dumps(data))
    monkeypatch.setenv("PAM_PERMISSIONS_FILE", str(f))
    perms.reload_policy()
    return f


def test_always_allow_then_reset(tmp_path, monkeypatch):
    f = _policy_copy(tmp_path, monkeypatch)
    assert perms.policy().decide("book_cab") == "ask"
    assert perms.always_allow("book_cab") is None
    assert (tmp_path / "permissions.local.json").exists()
    assert perms.policy().decide("book_cab") == "allow"
    assert perms.policy().decide("book_hotel") == "ask"  # only the one tool
    assert "book_cab" in perms.policy().describe()["always_allowed"]
    assert perms.clear_always_allow() == ["book_cab"]
    assert perms.policy().decide("book_cab") == "ask"
    assert f.read_text()  # team file untouched


def test_locked_and_team_ask_and_deny_refuse_grants(tmp_path, monkeypatch):
    _policy_copy(tmp_path, monkeypatch, {"permissions": {"ask": ["set_reminder"], "deny": []},
                                         "locked": ["email_*"]})
    assert "locked" in perms.always_allow("email_itinerary")
    assert "ask" in perms.always_allow("set_reminder")
    assert "blocked" in perms.always_allow("gmail_send")
    assert not (tmp_path / "permissions.local.json").exists()
    # a grant written before the lock is ignored and reported
    (tmp_path / "permissions.local.json").write_text(json.dumps({"permissions": {"allow": ["email_itinerary"]}}))
    p = perms.reload_policy()
    assert p.decide("email_itinerary") == "ask" and any("locked" in m for m in p.problems)


def test_permissions_command_shows_and_resets(tmp_path, monkeypatch):
    _policy_copy(tmp_path, monkeypatch)
    perms.always_allow("book_hotel")

    async def go(msg):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_perm_cmd", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    text = asyncio.run(go("/permissions"))
    assert "Always allowed" in text and "`book_hotel`" in text and "`gmail_send`" in text
    text = asyncio.run(go("/permissions reset"))
    assert text.startswith("Reset. I'll ask again before: `book_hotel`")


def test_loop_guard():
    g = rel.LoopGuard()
    args = {"city": "Goa"}
    assert not g.call("weather_forecast", args) and not g.call("weather_forecast", dict(args))
    assert g.call("weather_forecast", args)  # third identical call
    assert not g.result(False) and not g.result(False) and g.result(False)
    assert not g.result(True)


class _Repeater:
    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        for i in range(10):
            yield {"event": "on_tool_start", "name": "nearby_places", "run_id": f"r{i}", "parent_ids": [],
                   "data": {"input": {"city": "Goa", "kind": "beach"}}}
            yield {"event": "on_tool_end", "name": "nearby_places", "run_id": f"r{i}", "parent_ids": [],
                   "data": {"output": {"error": "Overpass timeout"}}}


def test_run_stops_on_loop(monkeypatch):
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))

    async def compose(llm, q, traces):
        return "Here's what I have."
    monkeypatch.setattr(main, "_compose_from_findings", compose)
    llm = SimpleNamespace(provider="gemini", model="x")

    async def go():
        return [json.loads(f[6:]) async for f in main.run_deep(_Repeater(), llm, "beaches in Goa", "t_loop")]
    evs = asyncio.run(go())
    notice = next(e for e in evs if e["type"] == "notice")
    assert notice["limit"] == "loop" and "repeating" in notice["message"]
    assert sum(1 for e in evs if e["type"] == "tool_call_start") <= 3


def test_circuit_breaker_skips_failing_tool(monkeypatch):
    rel.BREAKER.reset()
    calls = []

    def currency(amount: float, from_cur: str = "USD", to_cur: str = "INR") -> str:
        calls.append(1)
        raise RuntimeError("upstream 503")

    monkeypatch.setitem(main.TOOLS["currency"], "fn", currency)
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    tool = next(t for t in main.lc_tools() if t.name == "currency")
    for _ in range(3):
        try:
            tool.invoke({"amount": 10})
        except Exception:
            pass
    out = tool.invoke({"amount": 10})
    assert len(calls) == 3 and "temporarily unavailable" in out["error"]
    assert "currency" in main.circuits()
    rel.BREAKER.reset()
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_breaker_half_opens_after_cooldown():
    b = rel.CircuitBreaker(threshold=2, cooldown=0.01)
    b.record("t", False)
    b.record("t", False)
    assert b.open_for("t") > 0
    import time
    time.sleep(0.02)
    assert b.open_for("t") == 0      # one call allowed through
    b.record("t", False)             # it fails again → open right away
    assert b.open_for("t") > 0


def test_succeeded_reads_json_text():
    assert not rel.succeeded('{"error": "x"}') and rel.succeeded('{"ok": 1}') and not rel.succeeded("Error: boom")
