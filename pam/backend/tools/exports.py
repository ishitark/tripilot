"""Exports: itinerary PDF/MD + calendar .ics, served via /api/exports/{name}."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

from toolbase import register_tool
from . import db

EXPORTS_DIR = Path(__file__).resolve().parent.parent / "exports"
EXPORTS_DIR.mkdir(exist_ok=True)


def _safe_name(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "-_.")[:80]


def _md_to_lines(md: str) -> list:
    lines = []
    for ln in (md or "").splitlines():
        t = ln.strip()
        if t.startswith("### "):
            lines.append(("h", t[4:].strip()))
        elif t.startswith("## "):
            lines.append(("h", t[3:].strip()))
        elif t.startswith("# "):
            lines.append(("h", t[2:].strip()))
        elif t.startswith(("- ", "* ")):
            lines.append(("b", "• " + t[2:].strip()))
        elif re.match(r"^\d+\.\s", t):
            lines.append(("b", "• " + re.sub(r"^\d+\.\s", "", t)))
        elif t.startswith("|"):
            lines.append(("t", t))
        elif t:
            lines.append(("p", t))
    return lines


def _strip_md(t: str) -> str:
    t = re.sub(r"\*\*(.*?)\*\*", r"\1", t)
    t = re.sub(r"\*(.*?)\*", r"\1", t)
    t = re.sub(r"`(.*?)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    return t


def _pdf_safe(t: str) -> str:
    """fpdf2 core fonts are latin-1: swap unsupported glyphs."""
    return _strip_md(t).replace("₹", "Rs ").replace("•", "-").replace("→", "->")


@register_tool(description="Export a saved trip as PDF or Markdown file. Returns a download URL for the user.",
               risk="write")
def export_itinerary(trip_id: str, fmt: str = "pdf") -> Dict[str, Any]:
    """Make a file. fmt pdf|md. Example: export_itinerary('trip_a1b2c3d4','pdf')."""
    row = db.get_trip_row(trip_id)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    fmt = (fmt or "pdf").lower()
    if fmt not in ("pdf", "md"):
        return {"error": "fmt must be pdf or md"}
    title = row.get("title") or "Trip"
    head = (f"# {title}\n{row.get('destination', '')} · "
            f"{row.get('start_date', '')} · {row.get('days', '')} days · "
            f"₹{row.get('budget', '')} · {row.get('people', '')} people\n\n")
    body = (row.get("plan") or "") + ("\n\n## Packing\n" + row.get("packing", "") if row.get("packing") else "")
    name = _safe_name(f"{trip_id}.{fmt}")
    path = EXPORTS_DIR / name
    if fmt == "md":
        path.write_text(head + body)
    else:
        from fpdf import FPDF
        from fpdf.enums import XPos, YPos
        pdf = FPDF()
        pdf.set_auto_page_break(True, 20)
        pdf.add_page()

        def cell(txt, size=11, bold=False, h=6):
            pdf.set_font("Helvetica", "B" if bold else "", size)
            pdf.multi_cell(0, h, txt, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        cell(_pdf_safe(title), 18, True, 10)
        cell(_pdf_safe(head.split("\n", 1)[1] if "\n" in head else head))
        for kind, text in _md_to_lines(body):
            if kind == "h":
                cell(_pdf_safe(text), 13, True, 8)
            else:
                cell(_pdf_safe(text))
        pdf.output(str(path))
    return {"url": f"/api/exports/{name}", "name": name, "format": fmt}


@register_tool(description="Build a .ics calendar file for a trip (one event per day). Returns a download URL.",
               risk="write")
def create_calendar_file(trip_id: str) -> Dict[str, Any]:
    """Make calendar file. Example: create_calendar_file('trip_a1b2c3d4')."""
    import datetime
    row = db.get_trip_row(trip_id)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    try:
        sd = datetime.date.fromisoformat(str(row.get("start_date", "")))
    except Exception:
        return {"error": "trip has no valid start_date (YYYY-MM-DD)"}
    from icalendar import Calendar, Event
    cal = Calendar()
    cal.add("prodid", "-//TripPilot//Itinerary//EN")
    cal.add("version", "2.0")
    for i in range(max(1, int(row.get("days") or 1))):
        ev = Event()
        ev.add("summary", f"{row.get('title', 'Trip')} — Day {i + 1}")
        ev.add("dtstart", sd.fromordinal(sd.toordinal() + i))
        ev.add("description", f"{row.get('destination', '')}\nSee itinerary PDF for details.")
        cal.add_component(ev)
    name = _safe_name(f"{trip_id}.ics")
    (EXPORTS_DIR / name).write_bytes(cal.to_ical())
    return {"url": f"/api/exports/{name}", "name": name, "format": "ics"}
