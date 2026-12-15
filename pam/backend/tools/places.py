"""Places: Wikivoyage guides, OSM nearby search, OSRM routing. All free, no keys."""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List

from toolbase import register_tool, safe_get, cache_result

_KINDS = {
    "beach": [("natural", "beach")],
    "fort": [("historic", "castle"), ("historic", "fort")],
    "museum": [("tourism", "museum")],
    "restaurant": [("amenity", "restaurant")],
    "market": [("amenity", "marketplace"), ("shop", "market")],
    "viewpoint": [("tourism", "viewpoint")],
    "temple": [("amenity", "place_of_worship")],
    "church": [("amenity", "place_of_worship")],
    "lake": [("natural", "water"), ("leisure", "nature_reserve")],
    "park": [("leisure", "park"), ("leisure", "garden")],
    "hotel": [("tourism", "hotel"), ("tourism", "guest_house")],
}

# Overpass: only overpass-api.de is reachable from here (kumi/nchc/private.coffee/
# mail.ru tested dead). It is often overloaded (12 s timeouts), so it is now only
# the fallback behind Wikivoyage listings: one attempt, short server + client cap.
_OVERPASS_HOSTS = ["https://overpass-api.de/api/interpreter"]
_OVERPASS_TIMEOUT = 8
_SEARCH_RADIUS_M = 12000

# Wikivoyage listing templates ({{see|name=…|lat=…|long=…}}) per kind: curated,
# traveller-relevant places with coordinates, ~1 s, no overloaded server.
_LISTING_KINDS = {
    "beach": ({"see", "do"}, r"beach|shore|bay"),
    "fort": ({"see"}, r"fort|qila|garh|castle|palace|mahal"),
    "museum": ({"see"}, r"museum|gallery|memorial"),
    "restaurant": ({"eat", "drink"}, r""),
    "market": ({"buy", "see"}, r"market|bazaar|haat|mall"),
    "viewpoint": ({"see", "do"}, r"view|point|peak|top|hill|tower|sunset"),
    "temple": ({"see"}, r"temple|mandir|math|devi|dham|gurudwara|mosque|masjid|dargah"),
    "church": ({"see"}, r"church|cathedral|basilica|chapel"),
    "lake": ({"see", "do"}, r"lake|sagar|talab|\btal\b|lagoon|dam"),
    "park": ({"see", "do"}, r"park|garden|bagh|zoo|sanctuary|reserve"),
    "hotel": ({"sleep"}, r""),
}


def _geocode(city: str) -> Dict[str, Any]:
    from toolbase import cached_geocode
    return cached_geocode(city)


@register_tool(description="Travel guide for a place (Wikivoyage): See/Do/Eat/Get-around/Stay-safe sections with source URL. Use FIRST to learn a destination.")
@cache_result(ttl=3600)
def destination_guide(place: str) -> Dict[str, Any]:
    """Guide lookup. Example: destination_guide('Goa')."""
    import re
    last_err: Exception = ValueError("empty")
    for _attempt in range(2):  # one retry: Wikivoyage occasionally hiccups
        try:
            base = "https://en.wikivoyage.org/w/api.php"
            q = urllib.parse.quote(place)
            sec = json.loads(safe_get(
                f"{base}?action=query&prop=revisions&rvprop=content&rvslots=main"
                f"&rvsection=0&format=json&titles={q}").decode())
            pages = (sec.get("query") or {}).get("pages", {})
            intro = ""
            for p in pages.values():
                if "missing" not in p:
                    intro = ((p.get("revisions") or [{}])[0].get("slots", {})
                             .get("main", {}).get("*", ""))[:1200]
                    break
            intro = re.sub(r"\{\{[^{}]*\}\}", "", intro)  # {{templates}}
            intro = re.sub(r"\[\[(File|Image):[^\]]*\]\]", "", intro)  # media refs
            intro = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", intro)  # [[a|b]]→b
            intro = re.sub(r"'''?", "", intro)  # bold/italic markup
            intro = re.sub(r"thumb\|[^\s]*", "", intro)  # thumb|300px junk
            intro = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", intro)).strip()[:900]
            return {"place": place, "intro": intro,
                    "url": f"https://en.wikivoyage.org/wiki/{q}"}
        except Exception as e:
            last_err = e
    return {"error": f"guide failed: {last_err}"}


@cache_result(ttl=86400)
def _wikivoyage_page(place: str) -> Dict[str, Any]:
    """Listings ({{see/do/eat/drink/buy}}) + district subpages of a Wikivoyage page."""
    import re
    q = urllib.parse.urlencode({"action": "parse", "page": place, "prop": "wikitext",
                                "format": "json", "formatversion": 2, "redirects": 1})
    d = json.loads(safe_get(f"https://en.wikivoyage.org/w/api.php?{q}", 8).decode())
    wt = ((d.get("parse") or {}).get("wikitext") or "")
    title = (d.get("parse") or {}).get("title") or place
    out: List[Dict[str, Any]] = []
    for typ, body in re.findall(r"\{\{\s*(see|do|eat|drink|buy|sleep)\s*\|(.*?)\}\}", wt, re.S | re.I):
        f = {}
        for part in body.split("|"):
            k, _, v = part.partition("=")
            f[k.strip().lower()] = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", v).strip()
        name = f.get("name", "")
        if not name or len(name) > 80:
            continue
        try:
            lat, lon = float(f.get("lat") or ""), float(f.get("long") or f.get("lon") or "")
        except ValueError:
            lat = lon = None
        out.append({"type": typ.lower(), "name": name, "lat": lat, "lon": lon,
                    "text": " ".join(f.get(k, "") for k in ("alt", "content", "description"))[:300],
                    "page": title, "image": f.get("image", "")})
    # Region pages map their towns/sights as {{marker|name=[[X]]|lat|long}} — description
    # follows on the same line ("Anjuna — famous for its beach…").
    for body, rest in re.findall(r"\{\{\s*marker\s*\|(.*?)\}\}([^\n]*)", wt, re.S | re.I):
        f = {k.strip().lower(): v.strip() for k, _, v in (p.partition("=") for p in body.split("|"))}
        name = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", f.get("name", "")).strip()
        try:
            lat, lon = float(f.get("lat") or ""), float(f.get("long") or "")
        except ValueError:
            continue
        if name and len(name) <= 80:
            desc = re.sub(r"&\w+;|\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", lambda m: m.group(1) or " ", rest)
            out.append({"type": "see", "name": name, "lat": lat, "lon": lon,
                        "text": desc.strip()[:300], "page": title, "image": f.get("image", "")})
    # Big cities (London, Mumbai, Delhi…) keep listings on "City/District" subpages.
    districts = list(dict.fromkeys(re.findall(r"\[\[(" + re.escape(title) + r"/[^|\]#]+)", wt)))
    return {"listings": out, "districts": districts[:6]}


def _wikivoyage_listings(place: str) -> List[Dict[str, Any]]:
    return _wikivoyage_page(place)["listings"]


# Region/state pages hold few listings; their towns do. Read these in parallel.
_LISTING_REGIONS = {
    "goa": ["Calangute", "Anjuna", "Panaji", "Palolem"],
    "north goa": ["Calangute", "Anjuna", "Baga", "Arambol"],
    "south goa": ["Palolem", "Colva", "Margao"],
    "kerala": ["Kochi", "Munnar", "Alappuzha", "Varkala"],
    "rajasthan": ["Jaipur", "Udaipur", "Jodhpur", "Jaisalmer"],
    "himachal pradesh": ["Manali", "Shimla", "Dharamsala"],
    "kashmir": ["Srinagar", "Gulmarg", "Pahalgam"],
    "ladakh": ["Leh"],
    "andaman": ["Port Blair", "Havelock Island"],
    "coorg": ["Madikeri"],
}


def _listings_for(city: str) -> List[Dict[str, Any]]:
    pages = _LISTING_REGIONS.get(city.lower())
    if not pages:
        page = _wikivoyage_page(city)
        if len(page["listings"]) >= 8 or not page["districts"]:
            return page["listings"]
        pages = page["districts"][:4]
        extra = page["listings"]
    else:
        extra = []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:  # Wikimedia rate-limits bursts
        results = list(ex.map(lambda p: _safe_listings(p), pages))
    return extra + [x for r in results for x in r]


def _safe_listings(page: str) -> List[Dict[str, Any]]:
    try:
        return _wikivoyage_listings(page)
    except Exception:
        return []


_JUNK_NAME = re.compile(r"^\s*(this|that|these|those|here|there|the nearest)\b|^\W*$", re.I)


def _listing_places(city: str, kind: str, n: int) -> List[Dict[str, Any]]:
    import re
    types, pat = _LISTING_KINDS[kind]
    items = [x for x in _listings_for(city) if x["type"] in types]
    if pat:
        rx = re.compile(pat, re.I)
        # Name matches first ("Calangute Beach"), description-only matches after.
        items = ([x for x in items if rx.search(x["name"])]
                 + [x for x in items if not rx.search(x["name"]) and rx.search(x["text"])])
    items.sort(key=lambda x: x["lat"] is None)  # mappable first (stable: keeps name-match order)
    seen, uniq = set(), []
    for x in items:
        if _JUNK_NAME.search(x["name"]):
            continue  # Wikivoyage prose fragments like "this bus stop"
        if x["name"].lower() not in seen:
            seen.add(x["name"].lower())
            uniq.append(x)
    out = []
    for x in uniq[:n]:
        if x["lat"] is not None:
            url = f"https://www.openstreetmap.org/?mlat={x['lat']}&mlon={x['lon']}#map=15/{x['lat']}/{x['lon']}"
        else:
            url = f"https://en.wikivoyage.org/wiki/{urllib.parse.quote(x['page'].replace(' ', '_'))}"
        out.append({"name": x["name"], "lat": x["lat"], "lon": x["lon"], "url": url,
                    "image": _commons_thumb(x.get("image", ""))})
    return out


def _commons_thumb(file: str, width: int = 480) -> str:
    """Wikimedia Commons file name → thumbnail URL (CC-licensed; credit shown in the UI)."""
    file = (file or "").strip().removeprefix("File:").removeprefix("Image:")
    if not file or "{" in file or "<" in file:
        return ""
    return ("https://commons.wikimedia.org/wiki/Special:FilePath/"
            f"{urllib.parse.quote(file.replace(' ', '_'))}?width={width}")


@cache_result(ttl=86400)
def _wikipedia_thumbs(titles: tuple) -> Dict[str, str]:
    """One batched Wikipedia lookup: lead-image thumbnails for place names."""
    if not titles:
        return {}
    q = urllib.parse.urlencode({"action": "query", "prop": "pageimages", "piprop": "thumbnail",
                                "pithumbsize": 480, "titles": "|".join(titles[:20]),
                                "redirects": 1, "format": "json", "formatversion": 2})
    d = json.loads(safe_get(f"https://en.wikipedia.org/w/api.php?{q}", 6).decode()).get("query", {})
    alias = {}
    for m in (d.get("normalized") or []) + (d.get("redirects") or []):
        alias[m["to"]] = alias.get(m["from"], m["from"])
    out = {}
    for pg in d.get("pages") or []:
        src = (pg.get("thumbnail") or {}).get("source")
        if src:
            out[alias.get(pg["title"], pg["title"])] = src
    return out


def _add_images(found: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fill missing photos from Wikipedia (sights mostly; cafés rarely have one)."""
    missing = tuple(p["name"] for p in found if not p.get("image"))
    try:
        thumbs = _wikipedia_thumbs(missing) if missing else {}
    except Exception:
        thumbs = {}
    return [{**p, "image": p.get("image") or thumbs.get(p["name"], "")} for p in found]


@register_tool(description="Top nearby places by kind (beach, fort, museum, restaurant, market, viewpoint, temple, church, lake, park, hotel) with map links and photos. Use to build day plans; kind='hotel' for real places to stay. Max ~3 calls per trip — pick only the most relevant kinds.")
@cache_result(ttl=1800)
def nearby_places(city: str, kind: str = "beach", limit: int = 6) -> Dict[str, Any]:
    """Nearby search. Example: nearby_places('Goa','beach',8).
    Wikivoyage listings first (curated, ~1 s); OpenStreetMap/Overpass only as a
    fallback (one short attempt — it is frequently overloaded)."""
    kind = (kind or "beach").lower()
    if kind not in _KINDS:
        return {"error": f"kind must be one of {sorted(_KINDS)}"}
    n = max(1, min(int(limit), 10))
    city_name = (city or "").split(",")[0].strip()
    try:
        found = _listing_places(city_name, kind, n)
        if found:  # curated hits beat waiting on an overloaded Overpass
            return {"city": city_name, "kind": kind, "places": _add_images(found), "source": "wikivoyage.org"}
    except Exception:
        found = []
    try:
        loc = _geocode(city)
        lat, lon = loc["latitude"], loc["longitude"]
        tags = "".join(f'nwr["{k}"="{v}"](around:{_SEARCH_RADIUS_M},{lat},{lon});' for k, v in _KINDS[kind])
        d = json.loads(_overpass(f"[out:json][timeout:{_OVERPASS_TIMEOUT}];({tags});out center {n};"))
        out = []
        for el in d.get("elements", [])[:n]:
            name = el.get("tags", {}).get("name")
            la = el.get("lat") or (el.get("center") or {}).get("lat")
            lo = el.get("lon") or (el.get("center") or {}).get("lon")
            if name and la is not None and lo is not None:
                out.append({"name": name, "lat": round(la, 5), "lon": round(lo, 5),
                            "url": f"https://www.openstreetmap.org/?mlat={la}&mlon={lo}#map=15/{la}/{lo}"})
        if out:
            return {"city": loc.get("name", city), "kind": kind, "places": _add_images(out),
                    "source": "openstreetmap.org"}
    except Exception as e:
        if found:
            return {"city": city_name, "kind": kind, "places": found, "source": "wikivoyage.org"}
        return {"error": f"nearby failed: {e}"}
    if found:
        return {"city": city_name, "kind": kind, "places": found, "source": "wikivoyage.org"}
    return {"error": f"no {kind} places found near {city}"}


def _overpass(ql: str) -> str:
    """POST the query to the first healthy Overpass mirror (pooled keep-alive).
    Same SSRF posture as before: only the two allowlisted mirror hosts."""
    from toolbase import _guard_host, _pool
    import urllib.parse
    data = {"data": ql}
    last_err: Exception = ValueError("all overpass mirrors failed")
    for base in _OVERPASS_HOSTS:
        try:
            _guard_host(base)  # raises before any byte is sent
            r = _pool().post(base, data=data, timeout=_OVERPASS_TIMEOUT,
                             headers={"Content-Type": "application/x-www-form-urlencoded"})
            r.raise_for_status()
            return r.text
        except ValueError:
            raise
        except Exception as e:
            last_err = e
            continue
    raise last_err


@register_tool(description="Road distance + drive time between two places (OSRM, free). Use to order day routes.")
@cache_result(ttl=3600)
def travel_distance(from_place: str, to_place: str) -> Dict[str, Any]:
    """Route info. Example: travel_distance('Baga Beach','Fort Aguada')."""
    try:
        a = _geocode(from_place)
        b = _geocode(to_place)
        d = json.loads(safe_get(
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{a['longitude']},{a['latitude']};{b['longitude']},{b['latitude']}"
            f"?overview=false").decode())
        r = (d.get("routes") or [{}])[0]
        return {"from": from_place, "to": to_place,
                "km": round((r.get("distance") or 0) / 1000, 1),
                "minutes": round((r.get("duration") or 0) / 60),
                "source": "osrm"}
    except Exception as e:
        return {"error": f"route failed: {e}"}
