"""Backoff + retry-after, context-overflow compaction, idempotent writes (agent/reliability.py)."""
import asyncio
import json
from types import SimpleNamespace

import main
from agent import reliability as rel


class _Err(Exception):
    pass


def test_retry_after_from_headers_and_text():
    e = _Err("429 Too Many Requests")
    e.response = SimpleNamespace(headers={"retry-after": "7"})
    assert rel.retry_after(e) == 7
    assert rel.retry_after(_Err('RESOURCE_EXHAUSTED ... "retryDelay": "12s"')) == 12
    assert rel.retry_after(_Err("Please try again in 3.5s")) == 3.5
    assert rel.retry_after(_Err("boom")) is None


def test_backoff_is_capped_and_hint_wins():
    assert 7 <= rel.backoff_delay(0, 7) <= 7.5
    assert rel.backoff_delay(0, 999) == rel.MAX_RETRY_WAIT
    assert all(0 <= rel.backoff_delay(a) <= rel.MAX_RETRY_WAIT for a in range(10))


def test_overflow_is_not_retryable():
    e = _Err("400 This model's maximum context length is 128000 tokens")
    assert rel.is_overflow(e) and not rel.is_retryable(e)
    assert rel.is_retryable(_Err("503 UNAVAILABLE: overloaded"))
    assert not rel.is_retryable(_Err("401 invalid API key"))


def _fake_runs(monkeypatch, outcomes):
    """Each outcome: 'ok' | 'busy' | 'overflow' | 'dead' → what one run_deep call does."""
    calls = []

    async def fake_run_deep(agent, llm, user_input, thread_id, files=None):
        kind = outcomes[len(calls)]
        calls.append((llm.model, kind))
        if kind == "ok":
            yield main.sse({"type": "text_delta", "content": "plan"})
            yield main.sse({"type": "done", "trace_id": "t", "latency_ms": 1, "status": "complete"})
            return
        llm._provider_error = {"busy": _Err("429 rate limit, retry in 0s"),
                               "overflow": _Err("maximum context length exceeded"),
                               "dead": _Err("401 invalid API key")}[kind]
        if kind == "overflow":
            llm._context_overflow = True
        else:
            llm._provider_failed = True
        return
        yield  # pragma: no cover

    monkeypatch.setattr(main, "run_deep", fake_run_deep)
    return calls


def _collect(monkeypatch, outcomes, fallback=None):
    calls = _fake_runs(monkeypatch, outcomes)
    monkeypatch.setattr(main, "_fallback_chain", lambda: [fallback] if fallback else [])

    async def fake_build(p, m, mode="default", snap=None):
        return object()
    monkeypatch.setattr(main, "build_trip_agent_cached", fake_build)
    compacted = []

    async def fake_compact(tid, llm, focus=""):
        compacted.append(tid)
        return "summary"
    monkeypatch.setattr(main, "compact_thread", fake_compact)
    llm = SimpleNamespace(provider="gemini", model="primary")

    async def go():
        return [json.loads(f[6:]) async for f in main._run_with_recovery(object(), llm, "Goa", "t_rel")]
    return asyncio.run(go()), calls, compacted


def test_busy_provider_retried_then_succeeds(monkeypatch):
    evs, calls, _ = _collect(monkeypatch, ["busy", "ok"])
    assert [c[1] for c in calls] == ["busy", "ok"]
    assert any(e["type"] == "notice" and e["kind"] == "retry" for e in evs)
    assert [e["type"] for e in evs].count("done") == 1


def test_overflow_compacts_once_then_retries(monkeypatch):
    evs, calls, compacted = _collect(monkeypatch, ["overflow", "ok"])
    assert compacted == ["t_rel"] and len(calls) == 2
    assert any(e.get("kind") == "compacted" for e in evs)


def test_dead_key_goes_to_fallback_then_gives_up(monkeypatch):
    monkeypatch.setattr(main, "LLMClient", lambda p, m: SimpleNamespace(provider=p, model=m))
    evs, calls, _ = _collect(monkeypatch, ["dead", "dead"], fallback=("openrouter", "backup"))
    assert [c[0] for c in calls] == ["primary", "backup"]
    assert evs[-1] == {"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"}
    assert "isn't answering" in evs[-2]["content"]


def test_repeat_booking_in_same_chat_is_not_repeated(monkeypatch):
    calls = []

    def book_cab(trip_id: str, from_place: str, to_place: str, datetime: str):
        calls.append(1)
        return {"confirmation": f"SBX-{len(calls)}", "status": "SIMULATED"}

    monkeypatch.setitem(main.TOOLS["book_cab"], "fn", book_cab)
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    rel.IDEMPOTENCY.clear()
    tool = next(t for t in main.lc_tools() if t.name == "book_cab")
    args = {"trip_id": "t1", "from_place": "Airport", "to_place": "Baga", "datetime": "2026-11-14 10:00"}
    tok = rel.current_thread.set("chat_A")
    try:
        first, second = tool.invoke(args), tool.invoke(args)
        other = tool.invoke({**args, "to_place": "Calangute"})
    finally:
        rel.current_thread.reset(tok)
    tok = rel.current_thread.set("chat_B")
    try:
        other_chat = tool.invoke(args)
    finally:
        rel.current_thread.reset(tok)
    assert len(calls) == 3  # first, different args, different chat
    assert first["confirmation"] == "SBX-1" and second["confirmation"] == "SBX-1" and "_note" in second
    assert other["confirmation"] == "SBX-2" and other_chat["confirmation"] == "SBX-3"
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_compact_thread_moves_chat_to_new_checkpoint():
    from tools import db
    tid = "t_compact_unit"
    db.delete_messages(tid)
    db.add_message(tid, "user", "Plan 3 days in Goa for 2, budget 20k")
    db.add_message(tid, "assistant", "Day 1 Baga, Day 2 Fort Aguada, Day 3 Panjim")
    assert main._cp_thread(tid) == tid
    summary = asyncio.run(main.compact_thread(tid, SimpleNamespace(provider="mock", model="m")))
    assert "Goa" in summary
    assert main._cp_thread(tid).startswith(f"{tid}~c") and main._thread_summary(tid) == summary
    db.delete_messages(tid)
    db.delete_thread_row(tid)


class _QuotaGone:
    """A provider that is out of quota for the day."""
    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        raise _Err("429 RESOURCE_EXHAUSTED quota exceeded. Please retry in 4404s")
        yield  # pragma: no cover


def test_real_provider_failure_reaches_recovery(monkeypatch):
    """Regression: the no-findings apology used to swallow provider errors (no retry/fallback)."""
    llm = SimpleNamespace(provider="gemini", model="primary")

    async def go():
        return [json.loads(f[6:]) async for f in main.run_deep(_QuotaGone(), llm, "Plan Goa", "t_quota")]
    evs = asyncio.run(go())
    assert evs and all(e["type"] != "done" for e in evs)  # handed back quietly
    assert llm._provider_failed and not any("couldn't pull together" in e.get("content", "") for e in evs)


def test_long_retry_after_skips_straight_to_fallback(monkeypatch):
    calls = _fake_runs(monkeypatch, ["busy", "ok"])

    async def fake_run(agent, llm, user_input, thread_id, files=None):
        if not calls:
            calls.append((llm.model, "quota"))
            llm._provider_error = _Err("429 quota. Please retry in 4404s")
            llm._provider_failed = True
            return
        calls.append((llm.model, "ok"))
        yield main.sse({"type": "done", "trace_id": "t", "latency_ms": 1, "status": "complete"})
    monkeypatch.setattr(main, "run_deep", fake_run)
    monkeypatch.setattr(main, "_fallback_chain", lambda: [("openrouter", "backup")])
    monkeypatch.setattr(main, "LLMClient", lambda p, m: SimpleNamespace(provider=p, model=m))

    async def fake_build(p, m, mode="default", snap=None):
        return object()
    monkeypatch.setattr(main, "build_trip_agent_cached", fake_build)
    llm = SimpleNamespace(provider="gemini", model="primary")

    async def go():
        return [json.loads(f[6:]) async for f in main._run_with_recovery(object(), llm, "Goa", "t_rel2")]
    evs = asyncio.run(go())
    assert [c[0] for c in calls] == ["primary", "backup"]
    assert not any(e.get("kind") == "retry" for e in evs) and any(e.get("kind") == "fallback" for e in evs)
