"""Run budgets (agent/budgets.py) and their wiring into run_deep + the per-thread lock."""
import asyncio
import json
from types import SimpleNamespace

import main
from agent import budgets as b


def test_limits_trip_in_order(monkeypatch):
    r = b.RunBudget(provider="anthropic", max_tokens=1000, max_cost_usd=0, max_seconds=0, max_tool_calls=3)
    assert r.check() is None
    r.add_usage({"input_tokens": 600, "output_tokens": 500})
    assert r.check() == "tokens" and r.check() == "tokens"  # sticky
    assert "1,000 tokens" in r.notice()


def test_cost_uses_provider_price(monkeypatch):
    monkeypatch.setenv("PAM_PRICE_GEMINI", "1,2")
    r = b.RunBudget(provider="gemini", max_tokens=0, max_cost_usd=0.003, max_seconds=0)
    r.add_usage({"input": 1000, "output": 1000})  # 0.001 + 0.002
    assert r.check() == "cost" and r.usage()["cost_usd"] == 0.003


def test_no_notice_when_no_limit_hit():
    r = b.RunBudget(max_tool_calls=4)
    r.add_tool_call()
    assert r.check() is None and r.notice() == ""


def test_tool_cap_is_silent():
    r = b.RunBudget(max_tool_calls=1)
    r.add_tool_call()
    assert r.check() == "tool_calls" and r.notice() == ""


def test_thread_totals(monkeypatch):
    monkeypatch.setenv("PAM_THREAD_MAX_TOKENS", "100")
    b.record_thread("t_budget_unit", 60)
    assert not b.thread_over_limit("t_budget_unit")
    b.record_thread("t_budget_unit", 50)
    assert b.thread_over_limit("t_budget_unit")


class _TokenHungryAgent:
    """Streams model calls that each report 40k tokens, forever."""
    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        i = 0
        while True:
            i += 1
            out = SimpleNamespace(content=f"chunk {i}", usage_metadata={"input_tokens": 30000, "output_tokens": 10000})
            yield {"event": "on_chat_model_end", "name": "m", "run_id": f"r{i}", "parent_ids": [], "data": {"output": out}}
            await asyncio.sleep(0)


class _SlowAgent(_TokenHungryAgent):
    async def astream_events(self, inp, config=None, version=None):
        await asyncio.sleep(5)
        yield {"event": "noop"}


def _run(agent, monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    llm = SimpleNamespace(provider="gemini", model="test")

    async def go():
        return [json.loads(f[6:]) async for f in main.run_deep(agent, llm, "Plan Goa", "t_budget_run")]
    return asyncio.run(go())


def test_run_stops_on_token_budget(monkeypatch):
    evs = _run(_TokenHungryAgent(), monkeypatch, PAM_RUN_MAX_TOKENS="100000", PAM_RUN_MAX_SECONDS="0")
    notice = next(e for e in evs if e["type"] == "notice")
    assert notice["limit"] == "tokens"
    done = next(e for e in evs if e["type"] == "done")
    assert done["usage"]["input_tokens"] + done["usage"]["output_tokens"] >= 100000
    assert done["usage"]["input_tokens"] + done["usage"]["output_tokens"] <= 140000


def test_run_stops_on_wall_clock(monkeypatch):
    evs = _run(_SlowAgent(), monkeypatch, PAM_RUN_MAX_SECONDS="0.3")
    assert any(e["type"] == "notice" and e["limit"] == "time" for e in evs)
    assert evs[-2]["type"] == "done" or evs[-1]["type"] == "done"


def test_second_message_waits_then_reports_busy(monkeypatch):
    monkeypatch.setattr(main, "_THREAD_QUEUE_WAIT", 0.2)

    async def go():
        assert await main._acquire_run_slot("t_lock") is None
        busy = await main._acquire_run_slot("t_lock")
        main._release_run_slot("t_lock")
        again = await main._acquire_run_slot("t_lock")
        main._release_run_slot("t_lock")
        return busy, again
    busy, again = asyncio.run(go())
    assert busy and "still working" in busy
    assert again is None
