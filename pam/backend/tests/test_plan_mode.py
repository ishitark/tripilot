"""Plan mode: read-only plan graph, exit_plan_mode approval, hand-off to the normal agent."""
import asyncio
import json
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

import main
from agent.factory import build_trip_agent
from tools import db


class ScriptedModel(BaseChatModel):
    script: Any
    seen_tools: Any = None

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kw):
        if self.seen_tools is not None:
            self.seen_tools.extend(getattr(t, "name", None) or t.get("name", "") if isinstance(t, dict)
                                   else getattr(t, "name", "") for t in tools)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        return ChatResult(generations=[ChatGeneration(message=next(self.script))])


@tool
def weather_forecast(city: str) -> str:
    """Weather."""
    return "sunny"


@tool
def save_trip(title: str) -> str:
    """Save."""
    return "saved"


PROMPTS = {"main": "m", "researcher": "r", "logistics": "l", "booking": "b"}
PLAN = "## Plan\n- Day 1 Baga\n- Action: save the trip"


def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])


def _events(gen):
    async def go():
        return [json.loads(f[6:]) async for f in gen]
    return asyncio.run(go())


def _setup(monkeypatch, plan_script, normal_script, tools_seen=None):
    saver = InMemorySaver()
    plan_agent = build_trip_agent(ScriptedModel(script=iter(plan_script), seen_tools=tools_seen),
                                  [weather_forecast, save_trip], saver, PROMPTS, mode="plan")
    normal = build_trip_agent(ScriptedModel(script=iter(normal_script)),
                              [weather_forecast, save_trip], saver, PROMPTS)

    async def cached(p, m, mode="default", snap=None):
        return plan_agent if mode == "plan" else normal
    monkeypatch.setattr(main, "build_trip_agent_cached", cached)
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    return plan_agent


def test_plan_graph_is_read_only(monkeypatch):
    seen = []
    _setup(monkeypatch, [AIMessage(content="hi")], [], tools_seen=seen)
    agent = asyncio.run(main.build_trip_agent_cached("x", "y", "plan"))
    _events(main.run_deep(agent, SimpleNamespace(provider="gemini", model="s"), "plan Goa", "t_plan_ro"))
    assert "weather_forecast" in seen and "exit_plan_mode" in seen
    assert "save_trip" not in seen and "book_hotel" not in seen


def test_approve_leaves_plan_mode_and_carries_out(monkeypatch):
    tid = "t_plan_ok"
    db.set_thread_mode(tid, "plan")
    plan_agent = _setup(monkeypatch,
                        [_call("exit_plan_mode", {"plan": PLAN}, "p1"), AIMessage(content="On it.")],
                        [_call("save_trip", {"title": "Goa"}, "s1"), AIMessage(content="Saved your Goa trip.")])
    llm = SimpleNamespace(provider="gemini", model="s")
    first = _events(main.run_deep(plan_agent, llm, "Plan Goa", tid))
    card = next(e for e in first if e["type"] == "plan_approval")
    assert card["plan"] == PLAN and first[-1]["status"] == "awaiting_plan"

    out = _events(main._resume_plan(plan_agent, llm, tid, main.PlanDecision(type="approve")))
    types = [e["type"] for e in out]
    assert types[0] == "plan_decision" and db.thread_mode(tid) is None  # back to the default mode
    starts = [e for e in out if e["type"] == "agent_start"]
    assert starts and all(e.get("resumed") for e in starts)  # one turn, timeline kept
    assert any(e["type"] == "tool_call_end" and e["tool"] == "save_trip" for e in out)
    text = "".join(e.get("content", "") for e in out if e["type"] == "text_delta")
    assert "Saved your Goa trip." in text and "On it." not in text
    assert [e for e in out if e["type"] == "done"][-1]["status"] == "complete"


def test_reject_sends_reason_and_gets_a_new_plan(monkeypatch):
    tid = "t_plan_no"
    db.set_thread_mode(tid, "plan")
    plan_agent = _setup(monkeypatch,
                        [_call("exit_plan_mode", {"plan": PLAN}, "p1"),
                         _call("exit_plan_mode", {"plan": "## Plan v2 (cheaper)"}, "p2")], [])
    llm = SimpleNamespace(provider="gemini", model="s")
    _events(main.run_deep(plan_agent, llm, "Plan Goa", tid))
    out = _events(main._resume_plan(plan_agent, llm, tid, main.PlanDecision(type="reject", message="too pricey")))
    tool_end = next(e for e in out if e["type"] == "tool_call_end" and e["tool"] == "exit_plan_mode")
    assert "too pricey" in str(tool_end["result"])
    assert next(e for e in out if e["type"] == "plan_approval")["plan"] == "## Plan v2 (cheaper)"
    assert db.thread_mode(tid) == "plan"


def test_mode_command_and_patch():
    async def go(msg, tid):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, tid, "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    assert "**Mode: plan.**" in asyncio.run(go("/mode plan", "t_mode_cmd"))
    assert db.thread_mode("t_mode_cmd") == "plan"
    assert "**Mode: default.**" in asyncio.run(go("/mode default", "t_mode_cmd"))
    from fastapi.testclient import TestClient
    import os
    c = TestClient(main.app)
    h = {"x-pam-token": os.getenv("PAM_TOKEN", "")}
    assert c.patch("/api/threads/t_mode_cmd", json={"mode": "plan"}, headers=h).json()["mode"] == "plan"
    assert c.patch("/api/threads/t_mode_cmd", json={"mode": "yolo"}, headers=h).status_code == 400


def test_plan_written_as_text_still_goes_up_for_approval(monkeypatch):
    """The model ran out of tool budget (or just wrote the plan) without exit_plan_mode."""
    tid = "t_plan_text"
    db.set_thread_mode(tid, "plan")
    plan_agent = _setup(monkeypatch, [AIMessage(content=PLAN)],
                        [AIMessage(content="Done: trip saved.")])
    llm = SimpleNamespace(provider="gemini", model="s")
    first = _events(main.run_deep(plan_agent, llm, "Plan Goa", tid))
    assert next(e for e in first if e["type"] == "plan_approval")["plan"] == PLAN
    assert next(e for e in first if e["type"] == "done")["status"] == "awaiting_plan"
    assert db.pending_plan(tid) == PLAN

    out = _events(main._resume_plan(plan_agent, llm, tid, main.PlanDecision(type="edit", plan="## Edited")))
    assert next(e for e in out if e["type"] == "plan_decision")["plan"] == "## Edited"
    assert db.thread_mode(tid) is None and db.pending_plan(tid) == ""
    text = "".join(e.get("content", "") for e in out if e["type"] == "text_delta")
    assert "Done: trip saved." in text


def test_stored_plan_reject_asks_plan_agent_again(monkeypatch):
    tid = "t_plan_text_no"
    db.set_thread_mode(tid, "plan")
    plan_agent = _setup(monkeypatch, [AIMessage(content=PLAN), AIMessage(content="## Cheaper plan")], [])
    llm = SimpleNamespace(provider="gemini", model="s")
    _events(main.run_deep(plan_agent, llm, "Plan Goa", tid))
    out = _events(main._resume_plan(plan_agent, llm, tid, main.PlanDecision(type="reject", message="cheaper")))
    assert next(e for e in out if e["type"] == "plan_approval")["plan"] == "## Cheaper plan"
    assert db.thread_mode(tid) == "plan" and db.pending_plan(tid) == "## Cheaper plan"
