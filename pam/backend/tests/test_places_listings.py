"""nearby_places: Wikivoyage listings first (no network — safe_get is faked)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import places

WIKITEXT = """
== See ==
* {{see | name=Amber Fort | alt=Amer | lat=26.9855 | long=75.8513 | content=Hilltop [[fort]] palace.}}
* {{see | name=City Palace | lat=26.9258 | long=75.8237 | content=Royal residence.}}
* {{see | name=Science Centre | content=Near the beach, good for kids.}}
* {{do | name=Baga Beach | lat=15.556 | long=73.751 | content=Busy beach.}}
== Eat ==
* {{eat | name=Anokhi Cafe | lat=26.91 | long=75.80 | content=Salads.}}
{{marker|type=city|name=[[Anjuna]]|lat=15.58|long=73.74}} &mdash; flea market and a famous beach
See also [[Testville/North]] and [[Testville/South|South side]].
"""


def _fake_get(url, timeout=10, headers=None):
    return json.dumps({"parse": {"title": "Testville", "wikitext": WIKITEXT}}).encode()


def test_listings_markers_and_districts(monkeypatch):
    monkeypatch.setattr(places, "safe_get", _fake_get)
    page = places._wikivoyage_page.__wrapped__("Testville") if hasattr(places._wikivoyage_page, "__wrapped__") \
        else places._wikivoyage_page("Testville-1")
    names = [x["name"] for x in page["listings"]]
    assert {"Amber Fort", "City Palace", "Anokhi Cafe", "Baga Beach", "Anjuna"} <= set(names)
    anjuna = next(x for x in page["listings"] if x["name"] == "Anjuna")
    assert anjuna["lat"] == 15.58 and "beach" in anjuna["text"]
    assert page["districts"] == ["Testville/North", "Testville/South"]


def test_kind_filter_ranks_name_matches_first(monkeypatch):
    monkeypatch.setattr(places, "safe_get", _fake_get)
    monkeypatch.setattr(places, "_listings_for", lambda city: places._wikivoyage_page("Testville-2")["listings"])
    beaches = [p["name"] for p in places._listing_places("Testville", "beach", 6)]
    assert beaches[0] == "Baga Beach"                 # name match first
    assert "Science Centre" not in beaches[:2]        # description-only match ranks after mappable ones
    forts = [p["name"] for p in places._listing_places("Testville", "fort", 6)]
    assert forts[:2] == ["Amber Fort", "City Palace"]
    assert places._listing_places("Testville", "restaurant", 6)[0]["url"].startswith("https://www.openstreetmap.org/")


def test_nearby_places_skips_overpass_when_listings_found(monkeypatch):
    monkeypatch.setattr(places, "_listing_places", lambda c, k, n: [{"name": "Amber Fort", "lat": 1.0, "lon": 2.0, "url": "u"}])
    monkeypatch.setattr(places, "_overpass", lambda q: (_ for _ in ()).throw(AssertionError("overpass called")))
    r = places.nearby_places.__wrapped__("Jaipur", "fort", 6) if hasattr(places.nearby_places, "__wrapped__") \
        else places.nearby_places("Jaipur-unit", "fort", 6)
    assert r["source"] == "wikivoyage.org" and r["places"][0]["name"] == "Amber Fort"
