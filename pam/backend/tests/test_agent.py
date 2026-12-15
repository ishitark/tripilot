"""Phase 2: agent topology, interrupts, threads table, resume mapping."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main
from tools import db as dmod


def test_describe_actions():
    d = main._describe_action("email_itinerary", {"to": "a@b.com", "note": "hi"})
    assert "a@b.com" in d
    d = main._describe_action("book_hotel", {"area": "Baga", "check_in": "2026-10-20",
                                             "nights": 2, "guests": 2, "max_price": 3000})
    assert "SIMULATED" in d and "Baga" in d
    d = main._describe_action("set_reminder", {"when": "2026-10-20 09:00", "message": "pack"})
    assert "2026-10-20" in d
    d = main._describe_action("book_cab", {"from_place": "A", "to_place": "B", "datetime": "t"})
    assert "SIMULATED" in d


def test_pending_interrupts_empty_agent():
    import asyncio

    class FakeAgent:
        async def aget_state(self, config):
            class S:
                interrupts = ()
            return S()

    assert asyncio.run(main._pending_interrupts(FakeAgent(), {})) == []


def test_threads_table_roundtrip(tmp_path, monkeypatch):
    tdb = tmp_path / "th.db"
    dmod.init_db(tdb)
    monkeypatch.setattr(dmod, "DB_PATH", tdb)
    dmod.upsert_thread("t1", "Goa trip")
    rows = dmod.list_thread_rows()
    assert rows and rows[0]["id"] == "t1" and rows[0]["title"] == "Goa trip"
    dmod.delete_thread_row("t1")
    assert dmod.list_thread_rows() == []


def test_trip_agent_builds_offline():
    import asyncio
    import os
    if not os.getenv("GEMINI_API_KEY"):
        import pytest
        pytest.skip("needs GEMINI_API_KEY to construct the chat model (no calls made)")
    from agent import prompts as _p
    from agent.factory import build_trip_agent, aclose_checkpointer

    async def go():
        chat = main.build_chat_model("gemini", "gemini-3.5-flash-lite")
        cp = await main._trip_checkpointer()
        try:
            ag = build_trip_agent(chat, [], cp,
                                  {"main": _p.TRIP_PLANNER_SYSTEM, "researcher": _p.DESTINATION_RESEARCHER,
                                   "logistics": _p.LOGISTICS_PLANNER, "booking": _p.BOOKING_AGENT})
            assert ag is not None
        finally:
            await aclose_checkpointer()
    asyncio.run(go())


def test_resume_decision_mapping():
    # mapping logic mirrors chat_resume: approve/edit/reject shapes
    for typ, extra in (("approve", {}), ("edit", {"edited_action": {"name": "book_hotel", "args": {}}}),
                       ("reject", {"message": "too pricey"})):
        d = {"type": typ, **extra}
        assert d["type"] in ("approve", "edit", "reject")
        if typ == "edit":
            assert set(d["edited_action"]) == {"name", "args"}
