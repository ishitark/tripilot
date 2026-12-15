"""TripPilot backend smoke tests — fast, no LLM calls (mock provider + pure fns).
Run: /tmp/pamvenv/bin/python -m pytest pam/backend/tests/ -q
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main
from fastapi.testclient import TestClient


def test_registry_has_travel_core_tools():
    for t in ("web_lookup", "calculator", "page_reader", "weather", "currency",
              "time_now", "gmail_send"):
        assert t in main.TOOLS, t


def test_removed_tools_gone():
    for t in ("my_program_snapshot", "get_deal_status", "research_partner", "find_partners",
              "invite_partner", "create_collateral", "connector_api", "gmail_search",
              "slack_post", "notion_search", "shell", "read_file", "write_file", "list_dir",
              "dictionary", "github_repo", "arxiv_search", "hn_search", "save_note", "list_notes"):
        assert t not in main.TOOLS, t


def test_no_plugin_exec_loader():
    import ast
    src = Path(main.__file__).read_text()
    tree = ast.parse(src)
    names = {getattr(n, "id", getattr(getattr(n, "func", None), "attr", "")) for n in ast.walk(tree)
             if isinstance(n, ast.Name)}
    assert "load_plugins" not in src or "def load_plugins" not in src
    assert "exec(" not in src


def test_mock_routes_what_is_to_web():
    m = main.LLMClient("mock")._mock_route("what is goa like")
    assert m["tool_calls"][0]["name"] == "web_lookup"


def test_mock_final_synth_from_web_result():
    msgs = [{"role": "user", "content": "what is x"},
            {"role": "assistant",
             "content": '[round 1 tool results] [{"tool": "web_lookup", "result": '
                        '{"query": "x", "wikipedia": [{"title": "X", "summary": "X is great", '
                        '"url": "http://w"}], "instant_answer": null}, "error": null}]'}]
    m = main.LLMClient("mock")._mock_final(msgs)
    assert "X is great" in m["text"] and m["tool_calls"] == []


def test_eval_scorers_run():
    trace = {"output": "answer http://src", "tools": [{"tool": "web_lookup"}],
             "latency_ms": 5000, "eval": {"tool_success": True, "tool_count": 1}}
    s = main.run_eval_scorers(trace)
    assert s["used_a_tool"] == 1.0 and s["has_sources"] == 1.0 and s["no_hiccup"] == 1.0


def test_suggest_travel_branches():
    assert main.suggest_followups("q", ["web_lookup"])[-1] == "Plan a trip here"
    assert main.suggest_followups("q", [])[0] == "Plan 3 days in Goa"


def test_synth_fallback():
    t = [{"tool": "web_lookup",
          "result": {"query": "y", "wikipedia": [{"title": "Y", "summary": "Y facts", "url": "http://y"}],
                     "instant_answer": None}, "error": None}]
    out = main._synth_from_tools("y?", t)
    assert "Y facts" in out and "http://y" in out


def test_execute_tool_calculator():
    res, ms, err = asyncio.run(main.execute_tool("calculator", {"expression": "6*7"}))
    assert err is None and str(res).strip() == "42"


def test_safe_get_blocks_private():
    import pytest as _pt
    with _pt.raises(Exception):
        main.safe_get("http://127.0.0.1:8101/api/health", timeout=3)
    with _pt.raises(Exception):
        main.safe_get("http://169.254.169.254/", timeout=3)


def _client():
    return TestClient(main.app)


def test_api_health():
    r = _client().get("/api/health")
    assert r.status_code == 200 and r.json()["engine"] == "deepagents"


def test_removed_endpoints_gone():
    c = _client()
    for path in ["/admin", "/api/plugins", "/api/agents", "/api/connectors",
                 "/api/data"]:
        assert c.get(path).status_code == 404, path
    # deleted POST endpoints are gone behind the token gate (401 proves gate runs first)
    assert c.post("/api/skills", json={}).status_code == 401


def test_token_gate_blocks_anon_post():
    c = _client()
    r = c.post("/api/chat", json={"message": "hi", "thread_id": "x"})
    assert r.status_code == 401


def test_cors_preflight_open():
    c = _client()
    r = c.options("/api/chat", headers={
        "Origin": "http://127.0.0.1:8201",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-pam-token"})
    assert r.status_code == 200, r.status_code


def _auth():
    import os
    return {"X-PAM-Token": os.getenv("PAM_TOKEN", "")}


def test_trips_endpoint_lists_saved():
    c = _client()
    r = c.get("/api/trips")
    assert r.status_code == 200
    assert isinstance(r.json().get("trips"), list)


def test_synth_from_travel_tools():
    traces = [
        {"tool": "weather_forecast", "args": {}, "error": None,
         "result": {"city": "Udaipur", "days": [
             {"date": "2026-10-17", "tmax": 32, "tmin": 18, "rain_pct": 5}]}},
        {"tool": "nearby_places", "args": {}, "error": None,
         "result": {"kind": "fort", "places": [{"name": "City Palace"}, {"name": "Kumbhalgarh"}]}},
        {"tool": "budget_calc", "args": {}, "error": None,
         "result": {"grand_total": 15000, "budget": 20000, "remaining": 5000}},
        {"tool": "destination_guide", "args": {}, "error": None,
         "result": {"place": "Udaipur", "intro": "City of Lakes",
                    "url": "https://en.wikivoyage.org/wiki/Udaipur"}},
    ]
    out = main._synth_from_tools("Udaipur trip", traces)
    assert "City Palace" in out and "15000" in out.replace(",", "")
    assert "wikivoyage" in out and "Provider hiccup" not in out


def test_synth_empty_without_findings():
    # Truly nothing ran / everything errored -> honest apology (never silent).
    assert "couldn't pull together" in main._synth_from_tools("x", [])
    assert "couldn't pull together" in main._synth_from_tools(
        "x", [{"tool": "weather", "error": "boom"}])


class _FakeMsg:
    """Mimics langchain ToolMessage: result lives in .content, not a dict."""
    def __init__(self, content):
        self.content = content


def test_synth_unwraps_toolmessage_and_weather_string():
    # REGRESSION (Mumbai garba 2026-10-16): guide + weather succeeded but the
    # run answered "no usable results" because traces hold ToolMessage objects
    # and the `weather` tool returns a plain string — both were dropped.
    traces = [
        {"tool": "destination_guide", "args": {}, "error": None,
         "result": _FakeMsg('{"place": "Mumbai", "intro": "Mumbai is the largest city", '
                           '"url": "https://en.wikivoyage.org/wiki/Mumbai"}')},
        {"tool": "weather", "args": {}, "error": None,
         "result": _FakeMsg("Mumbai, India: 35.1°C, mostly clear, wind 1.9 km/h")},
        {"tool": "nearby_places", "args": {}, "error": None,
         "result": {"error": "nearby failed: 502 Server Error"}},
        {"tool": "nearby_places", "args": {}, "error": "timeout",
         "result": None},
    ]
    out = main._synth_from_tools("garba nights in Mumbai", traces)
    assert "couldn't pull together" not in out, out
    assert "Mumbai is the largest city" in out
    assert "35.1" in out


def test_synth_never_empty_with_findings():
    # Safety net: any successful trace -> user always sees data, never a bare apology.
    traces = [{"tool": "currency", "args": {}, "error": None,
               "result": _FakeMsg("100 USD = 8,300.00 INR (rate 83.0)")}]
    out = main._synth_from_tools("usd to inr", traces)
    assert "8,300" in out and "couldn't pull together" not in out


def test_compose_rescue_empty_without_findings():
    llm = main.LLMClient("mock")
    assert asyncio.run(main._compose_from_findings(llm, "q?", [])) == ""
    assert asyncio.run(main._compose_from_findings(
        llm, "q?", [{"tool": "weather", "error": "boom"}])) == ""


def test_compose_rescue_happy_path(monkeypatch):
    # Cap-hit rescue: findings -> composed answer (no tools, one LLM call).
    class _FakeChat:
        async def ainvoke(self, msgs):
            class _M:
                content = "Composed answer from findings"
            return _M()
    monkeypatch.setattr(main, "build_chat_model", lambda p, m: _FakeChat())
    llm = main.LLMClient("mock")
    traces = [{"tool": "weather", "args": {}, "error": None,
               "result": _FakeMsg("Mumbai, India: 35.1°C, mostly clear")}]
    assert asyncio.run(main._compose_from_findings(llm, "q?", traces)) == \
        "Composed answer from findings"


def test_scope_refusal_stream_contract():
    import asyncio
    import json
    async def collect():
        out = []
        async for frame in main._scope_refusal("t-scope", "write code"):
            assert frame.startswith("data: ")
            out.append(json.loads(frame[6:]))
        return out
    evs = asyncio.run(collect())
    types = [e["type"] for e in evs]
    assert types == ["agent_start", "text_delta", "suggestions", "done"]
    assert evs[-1]["status"] == "complete"
    assert "TripPilot" in evs[1]["content"]


def test_chat_mock_roundtrip_and_delete():
    c = _client()
    tid = "pytest-smoke-thread"
    with c.stream("POST", "/api/chat", headers=_auth(),
                  json={"message": "hi", "thread_id": tid, "provider": "mock"}) as r:
        body = "".join(line for line in r.iter_lines())
    assert '"type": "done"' in body
    hist = c.get(f"/api/threads/{tid}/history").json()
    assert (hist[0]["role"], hist[0]["content"]) == ("user", "hi")
    assert c.delete(f"/api/threads/{tid}", headers=_auth()).json()["ok"] is True
    assert all(t["thread_id"] != tid for t in c.get("/api/threads").json())


def test_thread_rename_and_archive():
    c = _client()
    tid = "t_pytest_meta"
    assert c.patch(f"/api/threads/{tid}", json={"title": "x"}).status_code == 401  # token gate
    try:
        assert c.patch(f"/api/threads/{tid}", json={"title": "Goa honeymoon"},
                       headers=_auth()).status_code == 200
        row = next(t for t in c.get("/api/threads").json() if t["thread_id"] == tid)
        assert row["title"] == "Goa honeymoon" and row["archived"] is False
        c.patch(f"/api/threads/{tid}", json={"archived": True}, headers=_auth())
        row = next(t for t in c.get("/api/threads").json() if t["thread_id"] == tid)
        assert row["archived"] is True and row["title"] == "Goa honeymoon"
    finally:
        c.delete(f"/api/threads/{tid}", headers=_auth())


def test_history_keeps_activity_events():
    """Reloaded chats must show their tool activity, not just text."""
    c = _client()
    tid = "pytest-transcript"
    try:
        with c.stream("POST", "/api/chat", headers=_auth(),
                      json={"message": "what is goa like", "thread_id": tid, "provider": "mock"}) as r:
            "".join(r.iter_lines())
        hist = c.get(f"/api/threads/{tid}/history").json()
        assert [m["role"] for m in hist[:2]] == ["user", "assistant"]
        asst = hist[1]
        types = [e["type"] for e in asst["events"]]
        assert types[0] == "agent_start" and types[-1] == "done"
        assert "tool_call_start" in types and "text_delta" not in types  # text lives in content
        assert asst["content"].strip() and asst["meta"]["status"] == "complete"
        assert asst["id"].startswith("m")
    finally:
        c.delete(f"/api/threads/{tid}", headers=_auth())
    assert c.get(f"/api/threads/{tid}/history").json() == []


def test_turn_recorder_merges_thinking_and_continues_after_approval(monkeypatch, tmp_path):
    from tools import db as dmod
    dmod.init_db(tmp_path / "rec.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "rec.db")
    rec = main.TurnRecorder.new_turn("t_rec", "Book a hotel in Goa")
    for ev in [{"type": "agent_start", "llm_provider": "p", "llm_model": "m"},
               {"type": "thinking_delta", "content": "a"}, {"type": "thinking_delta", "content": "b"},
               {"type": "text_delta", "content": "Need approval"},
               {"type": "approval_required", "interrupt_id": "i1", "tool": "book_hotel"},
               {"type": "done", "status": "awaiting_approval"}]:
        rec.feed(main.sse(ev))
    asst = dmod.last_message("t_rec", "assistant")
    assert [e["type"] for e in asst["events"]] == ["agent_start", "thinking_delta", "approval_required", "done"]
    assert asst["events"][1]["content"] == "ab" and asst["meta"]["status"] == "awaiting_approval"

    rec2 = main.TurnRecorder.continue_turn("t_rec", ["approve"])
    for ev in [{"type": "agent_start", "resumed": True}, {"type": "text_delta", "content": "Booked"},
               {"type": "done", "status": "complete"}]:
        rec2.feed(main.sse(ev))
    rows = dmod.list_messages("t_rec")
    assert [r["role"] for r in rows] == ["user", "assistant"]  # same turn, extended
    assert rows[1]["content"] == "Booked" and rows[1]["meta"]["status"] == "complete"
    assert "approval_decision" in [e["type"] for e in rows[1]["events"]]


def test_parse_followups_cleans_model_output():
    raw = 'Sure!\n```json\n["Make it cheaper under ₹10k", "Pack list for Jaipur", "make it cheaper under ₹10k", "x"]\n```'
    assert main.parse_followups(raw) == ["Make it cheaper under ₹10k", "Pack list for Jaipur"]
    assert main.parse_followups("no json here") == []


def test_smart_followups_falls_back_without_a_model():
    llm = main.LLMClient("mock")
    out = asyncio.run(main.smart_followups(llm, "weather in goa", "Sunny.", ["weather_forecast"]))
    assert out == main.suggest_followups("weather in goa", ["weather_forecast"])


def test_turn_context_note_is_stripped_from_history():
    tagged = main._with_date("plan goa")
    assert tagged.startswith("[context: today is") and "ANSWER STYLE" in tagged
    assert main._DATE_TAG_RE.sub("", tagged) == "plan goa"


def test_base_prompt_format_section_replaced_by_answer_style():
    texts, _ = main._trip_prompts()
    assert "FINAL ANSWER FORMAT" not in texts["main"] and "ANSWER STYLE" in texts["main"]
