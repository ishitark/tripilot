"""Phase 3: SSE contract — ids, thinking split, todos, sources, artifacts, trips,
done status, mock sub-agent + interrupt paths."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main


def test_split_thoughts_string():
    assert main._split_thoughts("hello") == ("hello", "")


def test_split_thoughts_parts():
    txt, thought = main._split_thoughts([
        {"type": "text", "text": "answer"},
        {"type": "text", "text": "hmm", "thought": True},
        {"type": "reasoning_content", "text": "plan"},
    ])
    assert txt == "answer" and thought == "hmmplan"


def test_extract_sources_web():
    r = {"wikipedia": [{"title": "Goa", "summary": "x", "url": "http://w/Goa"}],
         "web": [{"title": "T", "url": "http://t", "engine": "ddg"}],
         "instant_answer": None}
    s = main._extract_sources("web_lookup", {}, r)
    assert ("Goa", "http://w/Goa") in [(x["title"], x["url"]) for x in s]
    assert any(x["url"] == "http://t" for x in s)


def test_extract_sources_string_result():
    import json
    s = main._extract_sources("web_lookup", {},
                              json.dumps({"wikipedia": [{"title": "G", "url": "http://g"}]}))
    assert s and s[0]["url"] == "http://g"


def test_extract_sources_guide_places_weather():
    g = main._extract_sources("destination_guide", {},
                              {"place": "Thane", "intro": "x",
                               "url": "https://en.wikivoyage.org/wiki/Thane"})
    assert any(x["url"].endswith("/Thane") for x in g)
    p = main._extract_sources("nearby_places", {},
                              {"city": "Thane", "kind": "lake",
                               "places": [{"name": "Upvan Lake",
                                           "url": "https://www.openstreetmap.org/?mlat=1"}],
                               "source": "openstreetmap.org"})
    urls = [x["url"] for x in p]
    assert "https://www.openstreetmap.org/?mlat=1" in urls
    assert "https://www.openstreetmap.org/" in urls
    w = main._extract_sources("climate_typical", {}, {"city": "Thane", "month": 10})
    assert w and w[0]["url"] == "https://open-meteo.com/"
    assert main._extract_sources("calculator", {}, "42") == []


def test_extract_artifact_and_trip():
    a = main._extract_artifact("export_itinerary",
                               {"url": "/api/exports/x.pdf", "name": "x.pdf", "format": "pdf"})
    assert a == {"kind": "pdf", "url": "/api/exports/x.pdf", "name": "x.pdf"}
    assert main._extract_artifact("calculator", "42") is None
    t = main._extract_trip("save_trip", {"trip_id": "trip_1", "title": "Goa"})
    assert t == {"trip_id": "trip_1", "title": "Goa"}
    assert main._extract_trip("weather", "sunny") is None


def test_extract_todos():
    td = main._extract_todos({"todos": [{"content": "a", "status": "in_progress"},
                                        {"content": "b"}]})
    assert td == [{"content": "a", "status": "in_progress"}, {"content": "b", "status": "pending"}]
    assert main._extract_todos({}) is None
    assert main._extract_todos("nope") is None


def test_lf_url_none_without_client():
    assert main._lf_url(None) is None


def test_thread_titles_skip_greetings():
    assert main.thread_title_for("hii") is None
    assert main.thread_title_for("H") is None
    assert main.thread_title_for("hello!") is None
    assert main.thread_title_for("Plan 3 days in Goa") == "Plan 3 days in Goa"

def _stream_events(**kw):
    import asyncio
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    import os
    headers = {"X-PAM-Token": os.getenv("PAM_TOKEN", "")}
    with c.stream("POST", "/api/chat", headers=headers,
                  json={"thread_id": "p3t", "provider": "mock", **kw}) as r:
        body = "".join(line for line in r.iter_lines())
    c.delete("/api/threads/p3t", headers=headers)
    return body


def test_mock_tool_call_has_ids():
    import json
    body = _stream_events(message="what is goa")
    assert '"type": "tool_call_start"' in body
    assert '"id":' in body and '"parent_id":' in body
    assert '"type": "done"' in body


def test_mock_subagent_frames():
    body = _stream_events(message="__test_subagent__ goa")
    assert '"type": "subagent_start"' in body
    assert '"type": "subagent_end"' in body


def test_mock_interrupt_flow():
    body = _stream_events(message="__test_interrupt__ now")
    assert '"type": "approval_required"' in body
    assert '"tool": "book_hotel"' in body
    assert '"status": "awaiting_approval"' in body
