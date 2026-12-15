"""Batch 4: fallback chain, malformed-call cap, sub-agent budgets, context hygiene,
reminders, steering, output styles, tool contract, built-in sub-agents."""
import asyncio
import json
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

import main
import toolbase
from agent import budgets, middleware, permissions, reliability, settings, styles


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    f = tmp_path / "settings.json"
    f.write_text("{}")
    monkeypatch.setenv("PAM_SETTINGS_FILE", str(f))
    settings.reload()
    yield f
    monkeypatch.undo()
    settings.reload()


def write(f, data):
    f.write_text(json.dumps(data))
    settings.reload()


# ------------------------------------------------------------------ fallback chain
def test_fallback_chain_order_and_keys(cfg, monkeypatch):
    write(cfg, {"fallbackModels": ["groq/openai/gpt-oss-120b", "openai/gpt-4o-mini", "cerebras/gpt-oss-120b",
                                   "groq/openai/gpt-oss-120b"]})
    monkeypatch.delenv("TRIP_FALLBACK_MODEL", raising=False)
    have = {"GROQ_API_KEY", "CEREBRAS_API_KEY"}
    monkeypatch.setattr(main, "_load_key", lambda env, auth="": "k" if env in have else "")
    assert main._fallback_chain() == [("groq", "openai/gpt-oss-120b"), ("cerebras", "gpt-oss-120b")]
    assert not settings.set_key("fallbackModels", '["no-slash"]')[0]


def test_recovery_walks_the_chain(monkeypatch):
    """Main model down → first backup fails to build → second backup answers."""
    calls = []

    class LLM:
        def __init__(self, p, m):
            self.provider, self.model = p, m

    async def fake_run(agent, llm, text, tid, files=None):
        calls.append(agent)
        if agent == "main":
            llm._provider_failed, llm._provider_error = True, RuntimeError("401 API key expired")
            yield main.sse({"type": "done", "status": "error"})
        else:
            yield main.sse({"type": "text_delta", "content": f"hi from {agent}"})

    async def fake_build(p, m, mode=None, snap=None):
        if m == "broken":
            raise RuntimeError("no such model")
        return m
    monkeypatch.setattr(main, "run_deep", fake_run)
    monkeypatch.setattr(main, "build_trip_agent_cached", fake_build)
    monkeypatch.setattr(main, "LLMClient", LLM)
    monkeypatch.setattr(main, "_fallback_chain", lambda: [("x", "broken"), ("y", "backup2")])

    async def go():
        return [json.loads(f[6:]) async for f in main._run_with_recovery("main", LLM("gemini", "g"), "q", "t_chain")]
    evs = asyncio.run(go())
    assert calls == ["main", "backup2"]
    assert any(e.get("kind") == "fallback" and "backup2" in e["message"] for e in evs)
    assert evs[-1]["content"] == "hi from backup2"


# ------------------------------------------------------------------ malformed calls
def test_malformed_calls_are_capped():
    b = budgets.RunBudget()
    guard = reliability.LoopGuard()
    bad = AIMessage(content="", invalid_tool_calls=[{"name": "weather_forecast", "args": "{city:", "id": "1",
                                                     "error": "bad json", "type": "invalid_tool_call"}])
    for _ in range(2):
        main._budget_event(b, {"event": "on_chat_model_end", "data": {"output": bad}}, guard)
    assert b.stopped is None
    err = {"event": "on_tool_error", "name": "weather_forecast",
           "data": {"error": ValueError("1 validation error for weather_forecast\ncity\n  Field required")}}
    assert main._budget_event(b, err, guard)
    assert b.stopped == "malformed" and "malformed" in b.notice()
    assert not reliability.is_malformed(RuntimeError("HTTP 503 from Open-Meteo"))


# ------------------------------------------------------------------ sub-agent budgets
def test_subagent_middleware_from_settings(cfg):
    names = [type(m).__name__ for m in middleware.subagent_middleware("researcher")]
    assert names == ["ToolCallLimitMiddleware", "SubagentTimeBudget"]
    write(cfg, {"budgets": {"subagentMaxTools": 0, "subagentMaxSeconds": 0}})
    assert middleware.subagent_middleware("researcher") == []


def test_subagent_time_budget_hands_back_findings():
    mw = middleware.SubagentTimeBudget("researcher", 5)
    state = {"budget_started": time.time() - 10,
             "messages": [HumanMessage("research Hampi"), ToolMessage("Hampi: ruins, boulders", tool_call_id="1")]}
    out = mw.before_model(state, None)
    assert out["jump_to"] == "end" and "Hampi: ruins" in out["messages"][0].content
    assert mw.before_model({**state, "budget_started": time.time()}, None) is None


def test_graph_gets_budgets_and_builtins(monkeypatch):
    seen = {}
    import deepagents

    def capture(**kw):
        seen.update(kw)
        return object()
    monkeypatch.setattr(deepagents, "create_deep_agent", capture)
    from agent.factory import build_trip_agent
    from main import lc_tools
    build_trip_agent(object(), lc_tools(), None, {"main": "m", "researcher": "r", "logistics": "l", "booking": "b"})
    subs = {s["name"]: s for s in seen["subagents"]}
    assert {"researcher", "planner"} <= set(subs)
    assert all(t.name not in permissions.RISK_TIERS for t in subs["researcher"]["tools"])  # read-only
    assert [t.name for t in subs["planner"]["tools"]] == ["budget_calc"]
    assert all(any(type(m).__name__ == "SubagentTimeBudget" for m in s["middleware"]) for s in subs.values())
    kinds = [type(m).__name__ for m in seen["middleware"]]
    assert {"SteerMiddleware", "ReminderMiddleware", "ContextEditingMiddleware"} <= set(kinds)


# ------------------------------------------------------------------ reminders
def _req(messages, todos=None, system="base prompt"):
    from langchain.agents.middleware.types import ModelRequest
    return ModelRequest(model=None, messages=messages, system_message=SystemMessage(system),
                        state={"messages": messages, "todos": todos or []}, runtime=None, tools=[])


def test_mode_reminder_at_turn_start_only():
    mw = middleware.ReminderMiddleware("default")
    seen = []
    mw.wrap_model_call(_req([HumanMessage("plan Goa")]), lambda r: seen.append(r.system_message.content))
    assert "Mode for this chat: default" in seen[-1] and seen[-1].startswith("base prompt")
    mw.wrap_model_call(_req([HumanMessage("x"), AIMessage("y")]), lambda r: seen.append(r.system_message.content))
    assert seen[-1] == "base prompt"


def test_stale_todo_reminder():
    todos = [{"content": "check weather", "status": "in_progress"}]
    write_call = AIMessage("", tool_calls=[{"name": "write_todos", "args": {}, "id": "w"}])
    msgs = [HumanMessage("go"), write_call, ToolMessage("ok", tool_call_id="w")] + [AIMessage(f"step {i}") for i in range(3)]
    assert middleware.stale_todos(msgs, todos)
    assert not middleware.stale_todos(msgs[:4], todos)
    assert not middleware.stale_todos(msgs, [{"content": "x", "status": "completed"}])
    seen = []
    middleware.ReminderMiddleware("accept-writes").wrap_model_call(
        _req(msgs, todos), lambda r: seen.append(r.system_message.content))
    assert "task list hasn't been updated" in seen[-1]


# ------------------------------------------------------------------ steering
def test_steer_messages_join_the_next_model_call():
    tok = reliability.current_thread.set("t_steer")
    try:
        middleware.STEER.add("t_steer", "make it vegetarian")
        out = middleware.SteerMiddleware().before_model({"messages": []}, None)
        assert "make it vegetarian" in out["messages"][0].content
        assert middleware.SteerMiddleware().before_model({"messages": []}, None) is None
        assert middleware.STEER.delivered("t_steer") == ["make it vegetarian"]
    finally:
        reliability.current_thread.reset(tok)


# ------------------------------------------------------------------ output styles
def test_output_styles(cfg, tmp_path, monkeypatch):
    d = tmp_path / "styles"
    d.mkdir()
    (d / "hindi-friendly.md").write_text("---\ndescription: Simple English with Hindi place names\n---\nUse simple English.")
    monkeypatch.setenv("PAM_STYLES_DIR", str(d))
    assert set(styles.available()) == {"default", "concise", "detailed", "hindi-friendly"}
    write(cfg, {"outputStyle": "hindi-friendly"})
    assert "OUTPUT STYLE (hindi-friendly):\nUse simple English." in main._trip_prompts()[0]["main"]
    write(cfg, {"outputStyle": "concise"})
    assert "OUTPUT STYLE (concise)" in main._trip_prompts()[0]["main"]
    write(cfg, {"outputStyle": "nope"})
    assert "OUTPUT STYLE" not in main._trip_prompts()[0]["main"]


# ------------------------------------------------------------------ tool contract
def test_tool_contract_fields():
    assert main.TOOLS["book_cab"]["risk"] == "booking" and main.TOOLS["book_cab"]["idempotent"]
    assert main.TOOLS["export_itinerary"]["risk"] == "write" and not main.TOOLS["export_itinerary"]["idempotent"]
    assert main.TOOLS["weather_forecast"]["risk"] == "read"
    assert permissions.RISK_TIERS["save_trip"] == "write" and "weather_forecast" not in permissions.RISK_TIERS
    with pytest.raises(ValueError):
        toolbase.register_tool(risk="dangerous")


def test_declared_timeout_is_enforced(monkeypatch):
    def t_slow(city: str) -> dict:
        time.sleep(2)
        return {"ok": True}
    main.TOOLS["t_slow"] = {"fn": t_slow, "description": "Slow test tool for the timeout check.",
                            "signature": "(city: str)", "risk": "read", "idempotent": False, "timeout": 0.2}
    main._LC_TOOLS_CACHE.clear()
    try:
        tool = next(t for t in main.lc_tools() if t.name == "t_slow")
        with pytest.raises(Exception) as e:
            tool.invoke({"city": "Pune"})
        assert "timed out" in str(e.value)
    finally:
        main.TOOLS.pop("t_slow")
        main._LC_TOOLS_CACHE.clear()


# ------------------------------------------------------------------ commands
def _cmd(msg, tid="t_cmds"):
    async def go():
        return [json.loads(f[6:]) async for f in main.stream_agent_events(msg, tid, "mock", "mock")]
    evs = asyncio.run(go())
    return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta"), evs


def test_cost_rolls_up_all_chats():
    from tools import db
    db.add_message("t_cost_a", "assistant", "x", meta={"model": "gemini/flash", "usage": {
        "input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.01, "tool_calls": 1}})
    db.add_message("t_cost_b", "assistant", "y", meta={"model": "groq/oss", "usage": {
        "input_tokens": 500, "output_tokens": 100, "cost_usd": 0.0, "tool_calls": 0}})
    text, _ = _cmd("/cost", "t_cost_a")
    assert "**All chats**" in text and "| today |" in text and "gemini/flash: 1,200 tokens" in text


def test_model_doctor_export_style(monkeypatch, tmp_path):
    text, _ = _cmd("/model")
    assert "Model for this chat" in text and "Backups, in order" in text
    monkeypatch.setattr(main, "build_chat_model", lambda p, m: object())
    text, evs = _cmd("/model groq/openai/gpt-oss-120b")
    assert "Switched this chat" in text
    assert any(e["type"] == "model_switch" and e["model"] == "openai/gpt-oss-120b" for e in evs)
    assert "Unknown model" in _cmd("/model nope")[0]
    assert "**Doctor**" in _cmd("/doctor")[0]
    text, evs = _cmd("/export")
    assert "[Download this chat](/api/threads/t_cmds/export?format=md)" in text
    assert any(e["type"] == "artifact" and e["kind"] == "md" for e in evs)
    f = tmp_path / "settings.json"
    f.write_text("{}")
    monkeypatch.setenv("PAM_SETTINGS_FILE", str(f))
    settings.reload()
    try:
        assert "`/style concise`" in _cmd("/style")[0]
        assert "Saved for new chats" in _cmd("/style concise")[0]
        assert settings.live().get("outputStyle") == "concise"
        assert "No style called" in _cmd("/style nope")[0]
    finally:
        monkeypatch.undo()
        settings.reload()


# ------------------------------------------------------------------ steer API
def test_steer_endpoint_needs_a_running_turn():
    import os
    from fastapi.testclient import TestClient
    h = {"x-pam-token": os.getenv("PAM_TOKEN", "")}
    c = TestClient(main.app)
    assert c.post("/api/chat/steer", json={"thread_id": "t_idle", "text": "hi"}, headers=h).status_code == 409
    lock = main._THREAD_LOCKS.setdefault("t_busy", asyncio.Lock())

    async def hold():
        await lock.acquire()
    asyncio.run(hold())
    try:
        r = c.post("/api/chat/steer", json={"thread_id": "t_busy", "text": "card 4111 1111 1111 1111"}, headers=h)
        assert r.json()["ok"]
        assert "4111" not in middleware.STEER.pending("t_busy")[0]  # masked like any message
    finally:
        lock.release()
        middleware.STEER.drop("t_busy")


# ------------------------------------------------------------------ edit / branches
def test_edit_makes_a_branch_with_a_picker():
    import os
    from fastapi.testclient import TestClient
    from tools import db
    h = {"x-pam-token": os.getenv("PAM_TOKEN", "")}
    c = TestClient(main.app)
    tid = "t_branch_src"
    for i in range(2):
        db.add_message(tid, "user", f"question {i}")
        db.add_message(tid, "assistant", f"answer {i}")
    a = c.post(f"/api/threads/{tid}/fork", json={"keep_turns": 1, "edit": True}, headers=h).json()["thread_id"]
    b = c.post(f"/api/threads/{tid}/fork", json={"keep_turns": 1, "edit": True}, headers=h).json()["thread_id"]
    assert db.thread_parent(a) == (tid, 1)
    src = c.get(f"/api/threads/{tid}/branches").json()["branches"]
    assert src == [{"turn": 1, "current": 0, "options": [
        {"thread_id": tid, "title": "question 0"},
        {"thread_id": a, "title": "Edit: question 0"}, {"thread_id": b, "title": "Edit: question 0"}]}]
    mine = c.get(f"/api/threads/{b}/branches").json()["branches"]
    assert mine[0]["turn"] == 1 and mine[0]["current"] == 2 and len(mine[0]["options"]) == 3
    assert [m["content"] for m in db.list_messages(a)] == ["question 0", "answer 0"]
