"""Background, scheduled and event-triggered runs; notifications (agent/runs.py)."""
import asyncio
import json
from datetime import datetime

import pytest

import main
from agent import runs
from tools import db


def test_cron_next_runs():
    mon9 = runs.parse_cron("0 9 * * 1")
    assert mon9.next_after(datetime(2026, 10, 28, 12, 0)) == datetime(2026, 11, 2, 9, 0)  # Wed → Mon
    q = runs.parse_cron("*/15 9-10 * * *")
    assert q.next_after(datetime(2026, 1, 1, 9, 50)) == datetime(2026, 1, 1, 10, 0)
    assert q.next_after(datetime(2026, 1, 1, 10, 45)) == datetime(2026, 1, 2, 9, 0)
    either = runs.parse_cron("0 8 1 * 0")  # 1st of month OR Sunday
    assert either.next_after(datetime(2026, 11, 2, 9, 0)) == datetime(2026, 11, 8, 8, 0)
    assert runs.parse_cron("0 0 29 2 *").next_after(datetime(2026, 3, 1)) == datetime(2028, 2, 29, 0, 0)
    for bad in ("* * *", "60 * * * *", "0 25 * * *", "x * * * *", "0 0 31 2 *"):
        with pytest.raises(ValueError):
            runs.parse_cron(bad)
    assert runs.describe("0 9 * * 1") == "every Monday at 09:00"
    assert runs.describe("30 7 * * *") == "every day at 07:30"


def test_schedule_command_parsing():
    assert runs.parse_schedule_command("0 9 * * 1 | Weather for my trips") == ("0 9 * * 1", "Weather for my trips")
    for bad in ("0 9 * * 1 Weather", "0 9 * * | x", "0 9 * * 1 |  "):
        with pytest.raises(ValueError):
            runs.parse_schedule_command(bad)


def test_trigger_templates(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"triggers": {"trip.booked": {"prompt": "Pack for $destination: $PAYLOAD"},
                                          "Bad Name": {"prompt": "x"}, "empty": {}}}))
    trig, probs = runs.load_triggers(f)
    assert list(trig) == ["trip.booked"] and len(probs) == 2
    assert runs.render_trigger(trig["trip.booked"]["prompt"], {"destination": "Goa"}) == \
        'Pack for Goa: {"destination": "Goa"}'


def _bg(prompt, fake=None, monkeypatch=None, **kw):
    if fake is not None:
        monkeypatch.setattr(main, "stream_agent_events", fake)

    async def go():
        r = main.start_background(prompt, **kw)
        await main._BG_TASKS[r["id"]]
        return db.get_run(r["id"])
    return asyncio.run(go())


def test_background_run_records_and_notifies():
    r = _bg("/help")  # a command: runs fully offline
    assert r["status"] == "complete" and r["kind"] == "background" and "/compact" in r["summary"]
    msgs = db.list_messages(r["thread_id"])
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    note = db.list_notifications()[0]
    assert note["run_id"] == r["id"] and note["kind"] == "complete" and "finished" in note["message"]
    rows = main.list_threads()
    assert any(t["thread_id"] == r["thread_id"] and t["title"].startswith("Background:") for t in rows)


def test_background_waiting_for_approval_notifies(monkeypatch):
    async def fake(message, thread_id, provider=None, model=None, files=None):
        yield main.sse({"type": "approval_required", "tool": "book_cab", "args": {}, "interrupt_id": "i"})
        yield main.sse({"type": "done", "trace_id": "t1", "latency_ms": 1, "status": "awaiting_approval"})
    r = _bg("Book a cab", fake, monkeypatch)
    assert r["status"] == "awaiting_approval"
    assert "needs your approval" in db.list_notifications()[0]["message"]


def test_cancel(monkeypatch):
    async def slow(message, thread_id, provider=None, model=None, files=None):
        await asyncio.sleep(30)
        yield main.sse({"type": "done"})
    monkeypatch.setattr(main, "stream_agent_events", slow)

    async def go():
        r = main.start_background("long task")
        await asyncio.sleep(0.2)
        assert main.cancel_run(r["id"]) == {"ok": True}
        await asyncio.gather(main._BG_TASKS.get(r["id"]) or asyncio.sleep(0), return_exceptions=True)
        await asyncio.sleep(0.05)
        return db.get_run(r["id"])
    r = asyncio.run(go())
    assert r["status"] == "cancelled" and main.cancel_run(r["id"])["ok"] is False


def test_scheduler_tick_starts_due_schedules():
    async def go():
        s = main.create_schedule("0 9 * * 1", "/skills")
        db.update_schedule(s["id"], next_run="2026-01-01T09:00:00+05:30")
        started = main._scheduler_tick()
        await asyncio.gather(*[main._BG_TASKS[i] for i in started if i in main._BG_TASKS])
        return s, started
    s, started = asyncio.run(go())
    assert len(started) == 1
    run = db.get_run(started[0])
    assert run["kind"] == "scheduled" and run["source"] == s["id"] and run["status"] == "complete"
    after = next(x for x in db.list_schedules() if x["id"] == s["id"])
    assert after["next_run"] > after["last_run"]
    db.delete_schedule(s["id"])


def test_trigger_endpoint_starts_event_run(tmp_path, monkeypatch):
    f = tmp_path / "triggers.json"
    f.write_text(json.dumps({"triggers": {"trip.booked": {"prompt": "/skills $destination"}}}))
    monkeypatch.setenv("PAM_TRIGGERS_FILE", str(f))

    async def go():
        r = await main.fire_trigger("trip.booked", main.TriggerRequest(payload={"destination": "Goa"}))
        await main._BG_TASKS[r["id"]]
        missing = await main.fire_trigger("nope", main.TriggerRequest())
        return db.get_run(r["id"]), missing
    run, missing = asyncio.run(go())
    assert run["kind"] == "event" and run["source"] == "trip.booked" and run["prompt"] == "/skills Goa"
    assert missing.status_code == 404


def test_schedule_commands_and_notifications_api():
    async def go(msg):
        evs = [json.loads(f[6:]) async for f in main.stream_agent_events(msg, "t_sched_cmd", "mock", "mock")]
        return "".join(e.get("content", "") for e in evs if e["type"] == "text_delta")
    text = asyncio.run(go("/schedule 0 9 * * 1 | Weather for my trips"))
    assert "every Monday at 09:00" in text
    sid = text.split("`")[1]
    assert sid in asyncio.run(go("/schedules"))
    assert asyncio.run(go(f"/unschedule {sid}")) == "Stopped that schedule."
    assert "Couldn't schedule" in asyncio.run(go("/schedule every monday | x"))
    from fastapi.testclient import TestClient
    import os
    c = TestClient(main.app)
    n = c.get("/api/notifications").json()
    assert n["unread"] >= 1
    c.post("/api/notifications/read", json={}, headers={"x-pam-token": os.getenv("PAM_TOKEN", "")})
    assert c.get("/api/notifications").json()["unread"] == 0
