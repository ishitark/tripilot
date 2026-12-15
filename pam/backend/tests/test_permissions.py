"""Permission rules (agent/permissions.py) and their effect on the built agent."""
import json

import main
from agent import permissions as perms


def pol(data):
    return perms.build_policy({"permissions": data}, "test")


def test_shipped_file_matches_old_behaviour():
    p = perms.load_policy()
    assert p.problems == []
    for t in ("email_itinerary", "set_reminder", "book_hotel", "book_cab"):
        assert p.decide(t) == "ask"
    for t in ("gmail_send", "page_reader"):
        assert p.decide(t) == "deny"
    for t in ("weather_forecast", "save_trip", "export_itinerary"):
        assert p.decide(t) == "allow"


def test_precedence_deny_beats_ask_beats_allow():
    p = pol({"allow": ["save_*"], "ask": ["save_trip"], "deny": ["save_trip"]})
    assert p.decide("save_trip") == "deny"
    p = pol({"allow": ["save_*"], "ask": ["save_trip"]})
    assert p.decide("save_trip") == "ask"


def test_risky_tiers_ask_unless_named_explicitly():
    assert pol({"allow": ["book_*"]}).decide("book_hotel") == "ask"   # glob isn't enough
    assert pol({"allow": ["book_hotel"]}).decide("book_hotel") == "allow"
    assert pol({}).decide("email_itinerary") == "ask"                 # empty file still asks


def test_file_cannot_unblock_default_denies():
    p = pol({"allow": ["gmail_send"]})
    assert p.decide("gmail_send") == "deny"


def test_argument_deny_rule_checked_at_call_time():
    p = pol({"deny": ["email_itinerary(*@competitor.com)"]})
    assert p.decide("email_itinerary") == "ask"  # tool-level unaffected
    assert p.check_call("email_itinerary", {"trip_id": "t1", "to": "Me@Competitor.com"})
    assert p.check_call("email_itinerary", {"trip_id": "t1", "to": "me@gmail.com"}) is None


def test_bad_rules_reported_not_loosened(tmp_path):
    f = tmp_path / "p.json"
    f.write_text("{not json")
    p = perms.load_policy(f)
    assert p.problems and p.decide("gmail_send") == "deny" and p.decide("book_cab") == "ask"
    f.write_text(json.dumps({"permissions": {"ask": [42, "ok_tool"], "maybe": []}}))
    p = perms.load_policy(f)
    assert any("42" in m for m in p.problems) and any("maybe" in m for m in p.problems)
    assert p.decide("ok_tool") == "ask"


def test_denied_tool_not_given_to_agent(monkeypatch):
    monkeypatch.setattr(perms, "_POLICY", pol({"deny": ["currency"]}))
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    names = {t.name for t in main.lc_tools()}
    assert "currency" not in names and "weather_forecast" in names
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_wrapper_blocks_argument_rule(monkeypatch):
    monkeypatch.setattr(perms, "_POLICY", pol({"deny": ["travel_distance(*atlantis*)"]}))
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])
    tool = next(t for t in main.lc_tools() if t.name == "travel_distance")
    out = tool.invoke({"from_place": "Goa", "to_place": "Atlantis"})
    assert "Blocked by policy" in str(out)
    monkeypatch.setattr(main, "_LC_TOOLS_CACHE", [])


def test_permissions_endpoint():
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get("/api/permissions")
    assert r.status_code == 200 and "gmail_send" in r.json()["deny"] and r.json()["locked"] == []
