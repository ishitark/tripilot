"""Travel tool tests. HTTP is mocked; live APIs are @pytest.mark.live (skipped by default).
Run: /tmp/pamvenv/bin/python -m pytest pam/backend/tests/ -q
Live: /tmp/pamvenv/bin/python -m pytest pam/backend/tests/test_travel.py -q -m live
"""
import io
import json
import sys
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tools.db as db
from tools import weather as W
from tools import places as P
from tools import money as M
from tools import trips as T


def test_geocode_cached_across_modules():
    import toolbase
    toolbase._GEOCODE_CACHE.clear()
    toolbase._GEOCODE_AT.clear()
    calls = []

    def fake_get(url, timeout=15, headers=None):
        calls.append(url)
        return json.dumps({"results": [{"name": "Goa", "latitude": 15.3,
                                        "longitude": 74.1}]}).encode()

    with patch.object(toolbase, "safe_get", side_effect=fake_get):
        assert W._geocode("Goa")["name"] == "Goa"
        assert P._geocode("goa")["latitude"] == 15.3  # normalized hit, no 2nd call
    assert len(calls) == 1
    toolbase._GEOCODE_CACHE.clear()
    toolbase._GEOCODE_AT.clear()


def test_result_cache_hits_and_skips_errors():
    import toolbase
    toolbase.clear_result_cache()
    runs = []

    @toolbase.cache_result(ttl=60)
    def fake(city="x"):
        runs.append(city)
        if city == "bad":
            return {"error": "nope"}
        return {"city": city, "n": len(runs)}

    assert fake(city="Goa") == {"city": "Goa", "n": 1}
    assert fake(city="Goa") == {"city": "Goa", "n": 1}  # cached, no re-run
    assert runs == ["Goa"]
    fake(city="bad")
    fake(city="bad")
    assert runs == ["Goa", "bad", "bad"]  # errors never cached
    toolbase.clear_result_cache()
from tools import exports as E
from tools import actions as A


class FakeResp:
    def __init__(self, payload):
        self.payload = payload.encode() if isinstance(payload, str) else payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_safe_get_factory(mapping):
    """mapping: list of (substring, payload). Returns safe_get replacement
    (url, timeout, headers) -> bytes. Patch onto toolbase + tool modules."""
    def _fake(url, timeout=10, headers=None):
        for sub, payload in mapping:
            if sub in url:
                return payload.encode() if isinstance(payload, str) else payload
        raise AssertionError(f"unexpected URL: {url}")
    return _fake


def _patch_http(mapping):
    """Patch safe_get everywhere tools resolve it (toolbase for geocode,
    weather/places modules for their own fetches)."""
    import toolbase
    from unittest.mock import patch as _p
    return (_p.object(toolbase, "safe_get", side_effect=fake_safe_get_factory(mapping)),
            _p.object(W, "safe_get", side_effect=fake_safe_get_factory(mapping)),
            _p.object(P, "safe_get", side_effect=fake_safe_get_factory(mapping)))


GEO = json.dumps({"results": [{"latitude": 15.49, "longitude": 73.82, "name": "Goa"}]})
FORECAST = json.dumps({"daily": {
    "time": ["2026-10-20", "2026-10-21"],
    "temperature_2m_max": [31.0, 30.5], "temperature_2m_min": [24.0, 23.5],
    "precipitation_probability_max": [10, 60], "weathercode": [1, 61]}})
ARCHIVE = json.dumps({"daily": {
    "temperature_2m_max": [20.0] * 28, "temperature_2m_min": [5.0] * 28,
    "precipitation_sum": [0.0] * 20 + [3.0] * 8}})
VOYAGE = json.dumps({"query": {"pages": {"1": {"revisions": [{"slots": {"main": {"*": "Goa intro [[Beach|beaches]] here"}}}]}}}})
OVERPASS = json.dumps({"elements": [
    {"lat": 15.55, "lon": 73.75, "tags": {"name": "Baga Beach"}},
    {"lat": 15.50, "lon": 73.76, "tags": {"name": "Calangute Beach"}}]})
OSRM = json.dumps({"routes": [{"distance": 12500, "duration": 1500}]})
ERAPI = json.dumps({"rates": {"INR": 83.5}})


def test_weather_forecast_mocked():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("forecast", FORECAST)])
    with p1, p2, p3:
        r = W.weather_forecast("Goa", "2026-10-20", 2)
    assert r["city"] == "Goa" and len(r["days"]) == 2
    assert r["days"][1]["rain_pct"] == 60


def test_weather_forecast_far_dates_fall_back_to_climate():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("archive", ARCHIVE)])
    with p1, p2, p3:
        r = W.weather_forecast("Manali", "2027-12-01", 3)
    assert "error" not in r and r["avg_high"] == 20.0 and "forecast_note" in r


def test_weather_forecast_far_dates_error_when_climate_fails(monkeypatch):
    monkeypatch.setattr(W, "climate_typical", lambda city, month: {"error": "down"})
    r = W.weather_forecast("Goa", "2027-06-01", 3)
    assert "error" in r and "climate_typical" in r["error"]


def test_climate_typical_mocked():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("archive", ARCHIVE)])
    with p1, p2, p3:
        r = W.climate_typical("Manali", 12)
    assert r["avg_high"] == 20.0 and r["rainy_days"] == 8


def test_destination_guide_mocked():
    p1, p2, p3 = _patch_http([("wikivoyage", VOYAGE)])
    with p1, p2, p3:
        r = P.destination_guide("Goa")
    assert "Goa intro" in r["intro"] and "wikivoyage.org" in r["url"]


def test_nearby_places_mocked():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("overpass", OVERPASS)])
    with p1, p2, p3, patch("tools.places._overpass", return_value=OVERPASS):
        r = P.nearby_places("Goa", "beach", 5)
    assert len(r["places"]) == 2 and r["places"][0]["name"] == "Baga Beach"
    assert r["places"][0]["url"].startswith("https://www.openstreetmap.org")


def test_nearby_lake_park_kinds():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("overpass", OVERPASS)])
    with p1, p2, p3, patch("tools.places._overpass", return_value=OVERPASS):
        assert "places" in P.nearby_places("Thane", "lake", 5)
        assert "places" in P.nearby_places("Thane", "park", 5)


def test_nearby_bad_kind():
    assert "error" in P.nearby_places("Goa", "zoo")


def test_travel_distance_mocked():
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("osrm", OSRM)])
    with p1, p2, p3:
        r = P.travel_distance("Baga", "Aguada")
    assert r["km"] == 12.5 and r["minutes"] == 25


def test_thread_upsert_none_keeps_title(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t7.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t7.db")
    dmod.upsert_thread("t1", None)
    assert dmod.list_thread_rows()[0]["title"] == "New chat"
    dmod.upsert_thread("t1", "Goa plan")
    assert dmod.list_thread_rows()[0]["title"] == "Goa plan"
    dmod.upsert_thread("t1", None)  # greeting: title untouched
    assert dmod.list_thread_rows()[0]["title"] == "Goa plan"


def test_thread_trip_link(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t8.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t8.db")
    assert dmod.thread_trip("t1") is None
    row = dmod.insert_trip(title="Goa 3D", destination="Goa", start_date="2026-10-20",
                           days=3, budget=20000, people=2, plan="", items="[]")
    dmod.link_thread_trip("t1", row["id"])
    got = dmod.thread_trip("t1")
    assert got is not None
    assert got["destination"] == "Goa" and got["days"] == 3 and got["budget"] == 20000


def test_budget_calc():
    items = json.dumps([{"category": "stay", "label": "Hotel", "amount": 6000},
                        {"category": "food", "label": "Meals", "amount": 3000}])
    r = M.budget_calc(items, 20000)
    assert r["grand_total"] == 9000 and r["within_budget"] and r["remaining"] == 11000
    assert M.budget_calc(items, 5000)["within_budget"] is False


def test_trips_crud_and_versions(tmp_path, monkeypatch):
    import tools.db as dmod
    tdb = tmp_path / "t.db"
    dmod.init_db(tdb)
    monkeypatch.setattr(dmod, "DB_PATH", tdb)
    row = dmod.insert_trip(title="T", destination="Goa", start_date="2026-10-20",
                           days=3, budget=20000, people=2, plan="# Day 1", items="[]")
    assert row["id"].startswith("trip_")
    assert dmod.get_trip_row(row["id"])["title"] == "T"
    dmod.update_trip_row(row["id"], {"budget": 18000})
    assert dmod.get_trip_row(row["id"])["budget"] == 18000
    assert len(dmod.list_trip_rows()) == 1


def test_save_get_trip_tools(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t2.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t2.db")
    r = T.save_trip("Goa 3D", "Goa", "2026-10-20", 3, 20000, 2, "# plan", "[]")
    assert r["saved"] and T.get_trip(r["trip_id"])["destination"] == "Goa"
    u = T.update_trip(r["trip_id"], '{"budget": 15000}')
    assert u["updated"] is True


def test_packing_uses_forecast(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t3.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t3.db")
    r = T.save_trip("Goa 3D", "Goa", "2026-10-20", 2, 20000, 2, "", "[]")
    p1, p2, p3 = _patch_http([("geocoding", GEO), ("forecast", FORECAST)])
    with p1, p2, p3:
        p = T.create_packing_list(r["trip_id"])
    assert "Umbrella" in p["packing"]  # day 2 has 60% rain


def test_export_md_and_ics(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t4.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t4.db")
    r = T.save_trip("Goa 3D", "Goa", "2026-10-20", 2, 20000, 2, "# Day 1\nBeach", "[]")
    m = E.export_itinerary(r["trip_id"], "md")
    assert m["url"].endswith(".md")
    c = E.create_calendar_file(r["trip_id"])
    assert c["url"].endswith(".ics")
    for f in (m, c):
        (E.EXPORTS_DIR / f["name"]).unlink(missing_ok=True)


def test_export_pdf(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t5.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t5.db")
    r = T.save_trip("Goa 3D", "Goa", "2026-10-20", 2, 20000, 2, "# Day 1\n- Beach", "[]")
    m = E.export_itinerary(r["trip_id"], "pdf")
    assert m["url"].endswith(".pdf")
    assert (E.EXPORTS_DIR / m["name"]).stat().st_size > 500
    (E.EXPORTS_DIR / m["name"]).unlink()


def test_sandbox_bookings(tmp_path, monkeypatch):
    import tools.db as dmod
    dmod.init_db(tmp_path / "t6.db")
    monkeypatch.setattr(dmod, "DB_PATH", tmp_path / "t6.db")
    r = T.save_trip("Goa 3D", "Goa", "2026-10-20", 2, 20000, 2, "", "[]")
    h = A.book_hotel(r["trip_id"], "Baga", "2026-10-20", 2, 2, 3000)
    assert h["id"].startswith("SBX-") and "SIMULATED" in h["status"]
    c = A.book_cab(r["trip_id"], "Airport", "Baga", "2026-10-20 10:00")
    assert c["id"].startswith("SBX-") and "SIMULATED" in c["status"]


def test_reminder_bad_date():
    assert "Error" in A.set_reminder("trip_x", "tomorrow", "hi")


def test_email_without_config(monkeypatch):
    monkeypatch.delenv("GMAIL_USER", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    assert "EMAIL_NOT_CONFIGURED" in A._smtp_send("a@b.com", "s", "b")


@pytest.mark.live
def test_live_open_meteo():
    r = W.weather_forecast("Goa", "2026-10-20", 2)
    assert "days" in r and len(r["days"]) == 2


@pytest.mark.live
def test_live_overpass():
    r = P.nearby_places("Goa", "beach", 3)
    assert "places" in r and len(r["places"]) >= 1


@pytest.mark.live
def test_live_wikivoyage():
    r = P.destination_guide("Goa")
    assert len(r.get("intro", "")) > 50


@pytest.mark.live
def test_live_osrm():
    r = P.travel_distance("Mapusa", "Panjim")
    assert r.get("km", 0) > 0


@pytest.mark.live
def test_live_erapi():
    import json
    import urllib.request as _u
    d = json.loads(_u.urlopen(
        _u.Request("https://open.er-api.com/v6/latest/USD",
                   headers={"User-Agent": "t"}), timeout=15).read().decode())
    assert d["rates"]["INR"] > 0


def test_geocode_prefers_hint_then_india():
    """'Goa' used to resolve to Genoa (IT); Manali to a Tamil Nadu village."""
    from toolbase import _pick_place
    res = [{"name": "Genoa", "country_code": "IT", "admin1": "Liguria", "population": 580097},
           {"name": "Manali", "country_code": "IN", "admin1": "Tamil Nadu", "population": 35248},
           {"name": "Manali", "country_code": "IN", "admin1": "Himachal Pradesh", "population": 8096}]
    assert _pick_place(res, "Himachal Pradesh")["admin1"] == "Himachal Pradesh"
    assert _pick_place(res, "")["country_code"] == "IN"
    assert _pick_place(res[:1], "")["name"] == "Genoa"  # nothing better → first


def test_geocode_aliases_states_to_cities():
    from toolbase import _GEO_ALIASES
    assert _GEO_ALIASES["goa"][0] == "Panjim"
    assert _GEO_ALIASES["manali"][1] == "Himachal Pradesh"
