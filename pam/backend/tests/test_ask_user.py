"""ask_user: the agent asks, the run pauses, the next message resumes it (agent/ask.py)."""
import asyncio
import json
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

import main
from agent.factory import build_trip_agent


class ScriptedModel(BaseChatModel):
    """Returns the scripted messages in order; tools are accepted and ignored."""
    script: Any

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        return ChatResult(generations=[ChatGeneration(message=next(self.script))])


PROMPTS = {"main": "m", "researcher": "r", "logistics": "l", "booking": "b"}


def _agent(*replies):
    return build_trip_agent(ScriptedModel(script=iter(replies)), [], InMemorySaver(), PROMPTS)


def _events(gen):
    async def go():
        return [json.loads(f[6:]) async for f in gen]
    return asyncio.run(go())


def test_question_pauses_and_answer_resumes(monkeypatch):
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    agent = _agent(
        AIMessage(content="", tool_calls=[{"name": "ask_user", "id": "c1",
                                            "args": {"question": "How many people?", "options": ["1", "2", "4"]}}]),
        AIMessage(content="Great, a Goa plan for 2 people."),
    )
    llm = SimpleNamespace(provider="gemini", model="scripted")
    tid = "t_ask_unit"

    first = _events(main.run_deep(agent, llm, "Plan Goa next weekend", tid))
    ask = next(e for e in first if e["type"] == "ask_user")
    assert ask["question"] == "How many people?" and ask["options"] == ["1", "2", "4"]
    assert first[-1]["type"] == "done" and first[-1]["status"] == "awaiting_input"

    pending = asyncio.run(main._pending_interrupts(agent, {"configurable": {"thread_id": main._cp_thread(tid)}}))
    assert pending and pending[0]["kind"] == "ask"

    second = _events(main.run_deep_resumed(agent, llm, tid, [], resume={"answer": "2"}))
    tool_end = next(e for e in second if e["type"] == "tool_call_end" and e["tool"] == "ask_user")
    assert "The user answered: 2" in str(tool_end["result"])
    done = next(e for e in second if e["type"] == "done")
    assert done["status"] == "complete"
    assert "".join(e.get("content", "") for e in second if e["type"] == "text_delta") == \
        "Great, a Goa plan for 2 people."


def test_ask_rule_only_in_main_prompt():
    from agent.ask import ASK_RULE
    texts, _ = main._trip_prompts()
    assert ASK_RULE in texts["main"]
    assert all(ASK_RULE not in texts[k] for k in ("researcher", "logistics", "booking"))


def test_dispatcher_routes_answer_to_resume(monkeypatch):
    seen = {}

    async def fake_pending(tid, llm):
        return {"kind": "ask", "id": "i1", "question": "How many?", "options": []}

    async def fake_build(p, m, mode="default", snap=None):
        return object()

    async def fake_resumed(agent, llm, tid, cmds, resume=None):
        seen["resume"] = resume
        yield main.sse({"type": "done", "trace_id": "t", "latency_ms": 1, "status": "complete"})

    async def no_scope(*a, **k):
        raise AssertionError("an answer to the agent's own question skips the scope guard")

    monkeypatch.setattr(main, "pending_question", fake_pending)
    monkeypatch.setattr(main, "build_trip_agent_cached", fake_build)
    monkeypatch.setattr(main, "run_deep_resumed", fake_resumed)
    monkeypatch.setattr(main, "scope_decide", no_scope)
    _events(main.stream_agent_events("just me", "t_ask_dispatch", "gemini", "x"))
    assert seen["resume"] == {"answer": "just me"}


class _ToolHungryResume:
    """Resumed run that only calls tools (never writes text) until the cap stops it."""
    async def aget_state(self, config):
        from types import SimpleNamespace as NS
        return NS(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        for i in range(10):
            yield {"event": "on_tool_start", "name": "climate_typical", "run_id": f"r{i}", "parent_ids": [],
                   "data": {"input": {"city": "Madikeri", "month": i + 1}}}  # distinct calls: cap, not loop
            yield {"event": "on_tool_end", "name": "climate_typical", "run_id": f"r{i}", "parent_ids": [],
                   "data": {"output": {"city": "Madikeri", "avg_high": 25}}}


def test_resumed_run_hitting_tool_cap_still_answers(monkeypatch):
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))

    async def compose(llm, q, traces):
        compose.calls.append((q, len(traces)))
        return "Coorg it is: 3 days of coffee estates and waterfalls."
    compose.calls = []
    monkeypatch.setattr(main, "_compose_from_findings", compose)
    llm = SimpleNamespace(provider="gemini", model="scripted")
    evs = _events(main.run_deep_resumed(_ToolHungryResume(), llm, "t_ask_cap", [], resume={"answer": "Coorg"}))
    text = "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    assert text.startswith("Coorg it is") and compose.calls[0][1] == main.MAX_AGENT_TOOLS
    assert next(e for e in evs if e["type"] == "done")["status"] == "complete"


def test_long_options_trimmed_at_word_boundary():
    from agent.ask import _short
    s = _short("Siddapura / Kushalnagar (near coffee estates and elephant camps by the Cauvery river)")
    assert s.endswith("…") and len(s) <= 71 and "elephant ca…" not in s
    assert _short("Madikeri") == "Madikeri"
