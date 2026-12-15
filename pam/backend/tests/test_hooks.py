"""Hooks (agent/hooks.py): config, handlers, fail modes, and their effect on runs."""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

import main
from agent import hooks as hk


def cfg(data):
    return hk.parse_config({"hooks": data}, "test")


@pytest.fixture
def use(monkeypatch):
    def _use(data):
        c = cfg(data)
        monkeypatch.setattr(hk, "_CONFIG", c)
        return c
    yield _use
    hk.reload_config()


def test_config_validation():
    c = cfg({"Nope": [], "PreToolUse": [
        {"matcher": "book_(", "hooks": [{"type": "function", "function": "block_disposable_email"}]},
        {"matcher": "book_.*", "hooks": [{"type": "command", "command": "rm -rf /"},
                                         {"type": "function", "function": "missing"},
                                         {"type": "http", "url": "ftp://x"},
                                         {"type": "prompt", "prompt": " "},
                                         {"type": "function", "function": "block_disposable_email",
                                          "failMode": "maybe"}]}]})
    text = "\n".join(c.problems)
    for frag in ("unknown event `Nope`", "bad matcher", "don't run on the server", "no registered hook function",
                 "http(s)", "needs a `prompt`", "failMode must be"):
        assert frag in text
    assert len(c.handlers) == 1 and c.handlers[0].fail_mode == "open"
    assert c.for_event("PreToolUse", "book_cab") and not c.for_event("PreToolUse", "save_trip")


def test_shipped_config_loads():
    c = hk.load_config()
    assert c.problems == [] and c.handlers[0].function == "block_disposable_email"


def test_disposable_email_denied():
    r = hk.run("PreToolUse", {"tool_name": "email_itinerary", "tool_input": {"to": "x@mailinator.com"}},
               "email_itinerary", hk.load_config())
    assert r.block and "disposable" in r.reason
    ok = hk.run("PreToolUse", {"tool_name": "email_itinerary", "tool_input": {"to": "me@gmail.com"}},
                "email_itinerary", hk.load_config())
    assert not ok.block and ok.ran == 1


def test_fail_modes_and_parallel(monkeypatch):
    @hk.hook_function("_slow")
    def slow(ev):
        time.sleep(0.5)
        return {}

    @hk.hook_function("_boom")
    def boom(ev):
        raise RuntimeError("down")

    @hk.hook_function("_ctx")
    def ctx(ev):
        return {"additionalContext": "user prefers trains"}

    c = cfg({"UserPromptSubmit": [{"hooks": [
        {"type": "function", "function": "_slow", "timeout": 0.2, "failMode": "open"},
        {"type": "function", "function": "_boom", "failMode": "open"},
        {"type": "function", "function": "_ctx"}]}]})
    t0 = time.time()
    r = hk.run("UserPromptSubmit", {"prompt": "hi"}, cfg=c)
    assert not r.block and r.context == "user prefers trains" and r.ran == 3
    assert time.time() - t0 < 0.45  # timed out, not waited for
    closed = cfg({"UserPromptSubmit": [{"hooks": [{"type": "function", "function": "_boom", "failMode": "closed"}]}]})
    r = hk.run("UserPromptSubmit", {"prompt": "hi"}, cfg=closed)
    assert r.block and "unavailable" in r.reason


def test_http_hook_is_signed_and_decides(monkeypatch):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen["sig"], seen["body"] = self.headers.get("X-TripPilot-Signature"), body
            out = json.dumps({"hookSpecificOutput": {"permissionDecision": "deny",
                                                     "permissionDecisionReason": "over the trip budget"},
                              "additionalContext": "budget is 15k"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("PAM_HOOK_SECRET", "s3cret")
    c = cfg({"PreToolUse": [{"matcher": "book_.*", "hooks": [
        {"type": "http", "url": f"http://127.0.0.1:{srv.server_port}/hook"}]}]})
    r = hk.run("PreToolUse", {"tool_name": "book_hotel", "tool_input": {"area": "Baga"}}, "book_hotel", c)
    srv.shutdown()
    assert r.block and r.reason == "over the trip budget" and r.context == "budget is 15k"
    assert seen["sig"] == hk.sign(seen["body"], "s3cret")
    assert json.loads(seen["body"])["hook_event_name"] == "PreToolUse"


def test_prompt_hook_uses_judge(monkeypatch):
    prompts = []

    def judge(p):
        prompts.append(p)
        return '{"ok": false, "reason": "not a travel request"}'
    monkeypatch.setattr(hk, "_judge", judge)
    c = cfg({"UserPromptSubmit": [{"hooks": [{"type": "prompt", "prompt": "Is this travel? $ARGUMENTS"}]}]})
    r = hk.run("UserPromptSubmit", {"prompt": "write me a poem"}, cfg=c)
    assert r.block and r.reason == "not a travel request" and "write me a poem" in prompts[0]


def test_pre_and_post_tool_hooks_in_wrapper(monkeypatch, use):
    @hk.hook_function("_double_check")
    def dbl(ev):
        return {"hookSpecificOutput": {"updatedInput": {"to_cur": "EUR"}}}

    @hk.hook_function("_note")
    def note(ev):
        return {"additionalContext": f"checked {ev['tool_response']}"}

    use({"PreToolUse": [{"matcher": "currency", "hooks": [{"type": "function", "function": "_double_check"}]},
                        {"matcher": "travel_distance", "hooks": [{"type": "function", "function": "block_disposable_email"}]}],
         "PostToolUse": [{"matcher": "currency", "hooks": [{"type": "function", "function": "_note"}]}]})
    got = {}

    def currency(amount: float, from_cur: str = "USD", to_cur: str = "INR") -> str:
        got["to"] = to_cur
        return f"{amount} {to_cur}"

    monkeypatch.setitem(main.TOOLS["currency"], "fn", currency)
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    tool = next(t for t in main.lc_tools() if t.name == "currency")
    out = tool.invoke({"amount": 5})
    assert got["to"] == "EUR" and "[hook] checked 5.0 EUR" in out
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_pre_tool_deny_blocks_call(monkeypatch, use):
    @hk.hook_function("_deny")
    def deny(ev):
        return {"decision": "block", "reason": "no cabs after midnight"}
    use({"PreToolUse": [{"matcher": "travel_.*", "hooks": [{"type": "function", "function": "_deny"}]}]})
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    tool = next(t for t in main.lc_tools() if t.name == "travel_distance")
    out = tool.invoke({"from_place": "A", "to_place": "B"})
    assert "Blocked by a policy hook: no cabs after midnight" in out["error"]
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_user_prompt_hook_blocks_and_adds_context(monkeypatch, use):
    @hk.hook_function("_guard")
    def guard(ev):
        if "competitor" in ev["prompt"]:
            return {"decision": "block", "reason": "we don't plan trips for competitor offsites"}
        return {"additionalContext": "Loyalty member: gold"}
    use({"UserPromptSubmit": [{"hooks": [{"type": "function", "function": "_guard"}]}]})

    async def go(msg):
        return [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_hook_ups", "mock", "mock")]
    evs = asyncio.run(go("plan a competitor offsite in Goa"))
    text = "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    assert "competitor offsites" in text and evs[-1]["status"] == "blocked"

    seen = {}

    async def fake_legacy(user_input, *a, **k):
        seen["input"] = user_input
        yield main.sse({"type": "done", "trace_id": "t", "latency_ms": 1})
    monkeypatch.setattr(main, "stream_legacy_events", fake_legacy)
    asyncio.run(go("plan Goa"))
    assert "Loyalty member: gold" in seen["input"]


class _Talker:
    def __init__(self):
        self.runs = 0

    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        self.runs += 1
        out = SimpleNamespace(content=f"answer {self.runs}", usage_metadata={})
        yield {"event": "on_chat_model_end", "name": "m", "run_id": f"r{self.runs}", "parent_ids": [],
               "data": {"output": out}}


def test_stop_hook_continues_once(monkeypatch, use):
    calls = []

    @hk.hook_function("_more")
    def more(ev):
        calls.append(ev["stop_hook_active"])
        return {"decision": "block", "reason": "also add the packing list"}
    use({"Stop": [{"hooks": [{"type": "function", "function": "_more"}]}]})
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    agent = _Talker()

    async def go():
        return [json.loads(f[6:]) async for f in main.run_deep(agent, SimpleNamespace(provider="gemini", model="x"),
                                                                "Plan Goa", "t_hook_stop")]
    evs = asyncio.run(go())
    assert agent.runs == 2 and calls == [False, True]  # second stop is not blocked again
    assert any(e["type"] == "notice" and "packing list" in e["message"] for e in evs)
    assert [e["type"] for e in evs].count("done") == 1
