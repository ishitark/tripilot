"""Weather tools (Open-Meteo, free, no key)."""
from __future__ import annotations

import json
import urllib.parse
from datetime import date, datetime
from typing import Any, Dict, List

from toolbase import register_tool
from toolbase import cache_result
from toolbase import safe_get


def _get(url: str, timeout: int = 12) -> Any:
    import json
    return json.loads(safe_get(url, timeout).decode())


def _geocode(city: str) -> Dict[str, Any]:
    from toolbase import cached_geocode
    return cached_geocode(city)


@register_tool(description="Daily weather for REAL trip dates: max/min temp, rain chance, conditions. Use FIRST for any trip plan. Dates ≤16 days ahead; further out → use climate_typical.")
@cache_result(ttl=1800)
def weather_forecast(city: str, start_date: str, days: int = 3) -> Dict[str, Any]:
    """Date-aware forecast. start_date YYYY-MM-DD, days 1-7. Example: weather_forecast('Goa','2026-10-20',3)."""
    try:
        sd = datetime.strptime(start_date.strip(), "%Y-%m-%d").date()
    except Exception:
        return {"error": "start_date must be YYYY-MM-DD"}
    days = max(1, min(int(days or 3), 7))
    if (sd - date.today()).days > 16:
        # Beyond the forecast window: hand back typical climate instead of an error,
        # so a plan never ends up with a vague weather line.
        typ = climate_typical(city, sd.month)
        if isinstance(typ, dict) and not typ.get("error"):
            return {**typ, "forecast_note": f"{start_date} is beyond the 16-day forecast window; "
                                            "these are typical values for that month, not a forecast."}
        return {"error": f"{start_date} is beyond the 16-day forecast window — call climate_typical(city, month) instead."}
    try:
        loc = _geocode(city)
        ed = min(sd.fromordinal(sd.toordinal() + days - 1),
                 date.today().fromordinal(date.today().toordinal() + 16))
        w = _get(f"https://api.open-meteo.com/v1/forecast?latitude={loc['latitude']}"
                 f"&longitude={loc['longitude']}&daily=temperature_2m_max,temperature_2m_min,"
                 f"precipitation_probability_max,weathercode&timezone=auto"
                 f"&start_date={sd.isoformat()}&end_date={ed.isoformat()}")
        d = w.get("daily", {})
        out = []
        for i, day in enumerate(d.get("time", [])):
            out.append({"date": day,
                        "tmax": (d.get("temperature_2m_max") or [])[i] if i < len(d.get("temperature_2m_max") or []) else None,
                        "tmin": (d.get("temperature_2m_min") or [])[i] if i < len(d.get("temperature_2m_min") or []) else None,
                        "rain_pct": (d.get("precipitation_probability_max") or [])[i] if i < len(d.get("precipitation_probability_max") or []) else None,
                        "code": (d.get("weathercode") or [])[i] if i < len(d.get("weathercode") or []) else None})
        return {"city": loc.get("name", city), "days": out,
                "source": "open-meteo.com"}
    except Exception as e:
        return {"error": f"forecast failed: {e}"}


@register_tool(description="Typical weather for a city+month (last year's same month averages). Use when dates are beyond the 16-day forecast window.")
@cache_result(ttl=3600)
def climate_typical(city: str, month: int) -> Dict[str, Any]:
    """Climate normals. month 1-12. Example: climate_typical('Manali',12)."""
    try:
        month = max(1, min(int(month), 12))
        loc = _geocode(city)
        y = date.today().year - 1
        start, end = f"{y}-{month:02d}-01", f"{y}-{month:02d}-28"
        w = _get(f"https://archive-api.open-meteo.com/v1/archive?latitude={loc['latitude']}"
                 f"&longitude={loc['longitude']}&start_date={start}&end_date={end}"
                 f"&daily=temperature_2m_max,temperature_2m_min,precipitation_sum")
        d = w.get("daily", {})
        mx = [x for x in (d.get("temperature_2m_max") or []) if x is not None]
        mn = [x for x in (d.get("temperature_2m_min") or []) if x is not None]
        pr = [x for x in (d.get("precipitation_sum") or []) if x is not None]
        if not mx:
            return {"error": "no climate data"}
        return {"city": loc.get("name", city), "month": month,
                "avg_high": round(sum(mx) / len(mx), 1),
                "avg_low": round(sum(mn) / len(mn), 1) if mn else None,
                "rainy_days": sum(1 for x in pr if x > 1.0),
                "basis": f"daily averages, {y}-{month:02d} (open-meteo archive)",
                "source": "open-meteo.com"}
    except Exception as e:
        return {"error": f"climate failed: {e}"}
