"""Rewind, fork, search and export of chats."""
import asyncio
import json
import os
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

import main
from agent.factory import build_trip_agent
from tools import db


class Echo(BaseChatModel):
    """Answers 'answer to <last user text>'."""
    @property
    def _llm_type(self) -> str:
        return "echo"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        last = main._DATE_TAG_RE.sub("", main._content_text(messages[-1]))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"answer to {last}"))])


def _chat(monkeypatch, tid, turns):
    """Run real turns through run_deep and record them like the chat endpoint does."""
    agent = build_trip_agent(Echo(), [], InMemorySaver(), {"main": "m", "researcher": "r", "logistics": "l", "booking": "b"})

    async def cached(p, m, mode="default", snap=None):
        return agent
    monkeypatch.setattr(main, "build_trip_agent_cached", cached)
    monkeypatch.setattr(main, "LLMClient", lambda p, m: type("L", (), {"provider": "gemini", "model": "echo"})())
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    db.delete_messages(tid)
    for q in turns:
        db.add_message(tid, "user", q)
        if main._cmds.parse(q):
            db.add_message(tid, "assistant", "(command output)")
            continue

        async def go():
            return [json.loads(f[6:]) async for f in main.run_deep(agent, main.LLMClient(None, None), q, tid)]
        text = "".join(e.get("content", "") for e in asyncio.run(go()) if e["type"] == "text_delta")
        db.add_message(tid, "assistant", text)
    return agent


def _state(agent, tid):
    st = asyncio.run(agent.aget_state({"configurable": {"thread_id": main._cp_thread(tid)}}))
    return [main._DATE_TAG_RE.sub("", main._content_text(m)) for m in (st.values or {}).get("messages", [])]


H = {"x-pam-token": os.getenv("PAM_TOKEN", "")}


def test_rewind_drops_later_turns_everywhere(monkeypatch):
    tid = "t_rw"
    agent = _chat(monkeypatch, tid, ["plan goa", "/help", "make it cheaper"])
    assert _state(agent, tid)[-1] == "answer to make it cheaper"
    r = TestClient(main.app).post(f"/api/threads/{tid}/rewind", json={"keep_turns": 1}, headers=H).json()
    assert r["ok"] and r["removed"] == 4 and "not undone" in r["note"]
    assert [m["content"] for m in db.list_messages(tid)] == ["plan goa", "answer to plan goa"]
    assert _state(agent, tid) == ["plan goa", "answer to plan goa"]
    assert [m["content"] for m in main.thread_history_msgs(tid)] == ["plan goa", "answer to plan goa"]


def test_rewind_over_commands_only_keeps_agent_state(monkeypatch):
    tid = "t_rw_cmd"
    agent = _chat(monkeypatch, tid, ["plan goa", "/cost"])
    TestClient(main.app).post(f"/api/threads/{tid}/rewind", json={"keep_turns": 1}, headers=H)
    assert _state(agent, tid) == ["plan goa", "answer to plan goa"]
    assert len(db.list_messages(tid)) == 2


def test_fork_copies_up_to_a_turn_and_continues_separately(monkeypatch):
    tid = "t_fk"
    agent = _chat(monkeypatch, tid, ["plan goa", "make it cheaper"])
    c = TestClient(main.app)
    r = c.post(f"/api/threads/{tid}/fork", json={"keep_turns": 1}, headers=H).json()
    new = r["thread_id"]
    assert [m["content"] for m in db.list_messages(new)] == ["plan goa", "answer to plan goa"]
    assert _state(agent, new) == ["plan goa", "answer to plan goa"]
    assert len(db.list_messages(tid)) == 4  # original untouched
    row = next(t for t in c.get("/api/threads").json() if t["thread_id"] == new)
    assert row["title"].startswith("Fork: plan goa")


def test_rewind_validation(monkeypatch):
    _chat(monkeypatch, "t_rw_bad", ["plan goa"])
    r = TestClient(main.app).post("/api/threads/t_rw_bad/rewind", json={"keep_turns": 1}, headers=H)
    assert r.status_code == 400


def test_search_and_export():
    tid = "t_srch"
    db.delete_messages(tid)
    db.upsert_thread(tid, "Kerala backwaters")
    db.add_message(tid, "user", "Houseboat in Alleppey for 2 nights")
    db.add_message(tid, "assistant", "Here is a houseboat plan", [{"type": "tool_call_start", "tool": "nearby_places"}])
    c = TestClient(main.app)
    hits = c.get("/api/threads/search", params={"q": "alleppey"}).json()["results"]
    assert hits[0]["thread_id"] == tid and "Alleppey" in hits[0]["snippet"]
    assert c.get("/api/threads/search", params={"q": "backwaters"}).json()["results"][0]["thread_id"] == tid
    assert c.get("/api/threads/search", params={"q": "a"}).json()["results"] == []
    md = c.get(f"/api/threads/{tid}/export").text
    assert "**You:** Houseboat in Alleppey" in md and "_Tools: nearby_places_" in md
    js = c.get(f"/api/threads/{tid}/export", params={"format": "json"}).json()
    assert len(js["messages"]) == 2
