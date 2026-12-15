"""Trip CRUD + packing, backed by SQLite (tools/db.py)."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from toolbase import register_tool
from . import db


@register_tool(description="Save a trip plan to the trips database. Call when the user says save/keep it. Returns trip_id for later actions (export, email, book).",
               risk="write", idempotent=True)
def save_trip(title: str, destination: str, start_date: str, days: int,
              budget: float, people: int = 2, plan_markdown: str = "",
              items: str = "[]") -> Dict[str, Any]:
    """Persist a trip. items = JSON list like budget_calc. Example: save_trip('Goa 3D','Goa','2026-10-20',3,20000,2,'# Day 1...','[]')."""
    try:
        json.loads(items or "[]")
    except Exception:
        return {"error": "items must be valid JSON list"}
    row = db.insert_trip(title=title.strip() or "Untitled trip", destination=destination.strip(),
                         start_date=start_date.strip(), days=int(days or 1),
                         budget=float(budget or 0), people=int(people or 1),
                         plan=plan_markdown or "", items=items or "[]")
    return {"trip_id": row["id"], "title": row["title"], "saved": True}


@register_tool(description="Edit a saved trip (any field). Keeps a version history row automatically.",
               risk="write", idempotent=True)
def update_trip(trip_id: str, changes: str) -> Dict[str, Any]:
    """Patch a trip. changes = JSON object, e.g. '{"budget": 18000}'."""
    try:
        ch = json.loads(changes) if isinstance(changes, str) else changes
        if not isinstance(ch, dict):
            return {"error": "changes must be a JSON object"}
    except Exception:
        return {"error": "changes must be valid JSON"}
    row = db.update_trip_row(trip_id, ch)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    return {"trip_id": trip_id, "updated": True, "title": row.get("title")}


@register_tool(description="Read one saved trip with its full plan.")
def get_trip(trip_id: str) -> Dict[str, Any]:
    """Fetch a trip. Example: get_trip('trip_a1b2c3d4')."""
    row = db.get_trip_row(trip_id)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    return row


@register_tool(description="List saved trips (id, title, destination, dates, budget).")
def list_trips() -> Dict[str, Any]:
    """Show all trips."""
    return {"trips": db.list_trip_rows()}


@register_tool(description="Weather-aware packing checklist for a trip, stored on it.",
               risk="write")
def create_packing_list(trip_id: str) -> Dict[str, Any]:
    """Build checklist from real forecast. Example: create_packing_list('trip_a1b2c3d4')."""
    row = db.get_trip_row(trip_id)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    from .weather import weather_forecast
    import datetime
    try:
        days = int(row.get("days") or 1)
        fc = weather_forecast(row.get("destination", ""), row.get("start_date", ""), days)
    except Exception as e:
        return {"error": f"packing failed: {e}"}
    items = ["IDs + tickets (phone + printout)", "Chargers + power bank", "Basic medicines",
             f"Clothes for {days} days"]
    rainy = any((d.get("rain_pct") or 0) >= 40 for d in (fc.get("days") or []))
    cold = any((d.get("tmin") if d.get("tmin") is not None else 99) < 12 for d in (fc.get("days") or []))
    hot = any((d.get("tmax") if d.get("tmax") is not None else 0) > 32 for d in (fc.get("days") or []))
    if rainy:
        items += ["Umbrella / raincoat", "Waterproof bag covers", "Quick-dry footwear"]
    if cold:
        items += ["Jacket + layers", "Woolen cap"]
    if hot:
        items += ["Sunscreen SPF50", "Cap + sunglasses", "Extra water bottle"]
    if "beach" in str(row.get("plan", "")).lower() or "goa" in str(row.get("destination", "")).lower():
        items += ["Swimwear", "Beach towel", "Flip-flops"]
    packing = "\n".join(f"- [ ] {i}" for i in items)
    db.update_trip_row(trip_id, {"packing": packing})
    return {"trip_id": trip_id, "packing": packing, "weather_basis": fc.get("days", [])[:days]}
