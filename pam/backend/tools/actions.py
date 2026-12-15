"""External (approval-gated) actions + reminders.

interrupt_on = email_itinerary, set_reminder, book_hotel, book_cab (Phase 2).
Sandbox bookings never touch money: IDs are SBX-*, result always says SIMULATED.
"""
from __future__ import annotations

import asyncio
import os
import secrets
from datetime import datetime
from typing import Any, Dict

from toolbase import register_tool
from . import db
from .exports import export_itinerary


def _smtp_send(to: str, subject: str, body: str, attachment: str = "") -> str:
    import demo
    if demo.enabled():  # hosted public demo: never send real email
        return demo.simulated_email(to, subject)
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.application import MIMEApplication
    user = os.getenv("GMAIL_USER", "")
    pw = os.getenv("GMAIL_APP_PASSWORD", "")
    if not user or not pw:
        return "EMAIL_NOT_CONFIGURED: set GMAIL_USER + GMAIL_APP_PASSWORD in backend/.env"
    msg = MIMEMultipart()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(body))
    if attachment:
        from pathlib import Path
        p = Path(attachment)
        if p.exists():
            with open(p, "rb") as f:
                part = MIMEApplication(f.read(), Name=p.name)
            part["Content-Disposition"] = f'attachment; filename="{p.name}"'
            msg.attach(part)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
        s.login(user, pw)
        s.sendmail(user, [to], msg.as_string())
    return f"Sent to {to}."


@register_tool(description="Email the trip itinerary PDF to someone. NEEDS HUMAN APPROVAL (interrupt). Attach the note if given.",
               risk="external_send", idempotent=True)
def email_itinerary(trip_id: str, to: str, note: str = "") -> str:
    """Mail the PDF. Example: email_itinerary('trip_x','mom@gmail.com','Goa plan inside!')."""
    row = db.get_trip_row(trip_id)
    if not row:
        return f"Error: trip not found: {trip_id}"
    exp = export_itinerary(trip_id, "pdf")
    if exp.get("error"):
        return f"Error: {exp['error']}"
    from pathlib import Path
    pdf_path = str(Path(__file__).resolve().parent.parent / "exports" / exp["name"])
    body = (f"Hi!\n\nHere's the itinerary for {row.get('title', '')} "
            f"({row.get('destination', '')}, {row.get('start_date', '')}).\n\n{note}\n\n— TripPilot")
    return _smtp_send(to, f"Itinerary: {row.get('title', '')}", body, pdf_path)


@register_tool(description="Set a reminder email for a trip (date/time + message). NEEDS HUMAN APPROVAL. Fires to your own Gmail.",
               risk="external_send", idempotent=True)
def set_reminder(trip_id: str, when: str, message: str) -> str:
    """Schedule reminder. when = 'YYYY-MM-DD HH:MM'. Example: set_reminder('trip_x','2026-10-20 09:00','Pack bags!')."""
    try:
        fire = datetime.strptime(when.strip(), "%Y-%m-%d %H:%M")
    except Exception:
        return "Error: when must be 'YYYY-MM-DD HH:MM' (24h)."
    r = db.add_reminder(trip_id, fire.isoformat(), message[:500])
    return (f"Reminder #{r['id']} set for {fire.strftime('%d %b %Y, %H:%M')} "
            f"(emails your Gmail when due).")


def _booking_id(prefix: str) -> str:
    return f"{prefix}-" + secrets.token_hex(3).upper()


def _store_booking(trip_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    import json
    row = db.get_trip_row(trip_id)
    if not row:
        return {"error": f"trip not found: {trip_id}"}
    try:
        bookings = json.loads(row.get("bookings") or "[]")
    except Exception:
        bookings = []
    bookings.append(entry)
    db.update_trip_row(trip_id, {"bookings": json.dumps(bookings)})
    return entry


@register_tool(description="SANDBOX hotel booking (no payment, fake confirmation). NEEDS HUMAN APPROVAL.",
               risk="booking", idempotent=True)
def book_hotel(trip_id: str, area: str, check_in: str, nights: int,
               guests: int = 2, max_price: int = 0) -> Dict[str, Any]:
    """Fake book. Example: book_hotel('trip_x','Baga','2026-10-20',2,2,3000)."""
    entry = {"kind": "hotel", "id": _booking_id("SBX"), "area": area, "check_in": check_in,
             "nights": int(nights or 1), "guests": int(guests or 1),
             "max_price": int(max_price or 0), "status": "SIMULATED BOOKING, no payment made"}
    return _store_booking(trip_id, entry)


@register_tool(description="SANDBOX cab booking (no payment, fake confirmation). NEEDS HUMAN APPROVAL.",
               risk="booking", idempotent=True)
def book_cab(trip_id: str, from_place: str, to_place: str, datetime: str) -> Dict[str, Any]:
    """Fake book. Example: book_cab('trip_x','Airport','Baga','2026-10-20 10:00')."""
    entry = {"kind": "cab", "id": _booking_id("SBX"), "from": from_place, "to": to_place,
             "at": datetime, "status": "SIMULATED BOOKING, no payment made"}
    return _store_booking(trip_id, entry)


_started = False


def ensure_reminder_loop():
    """Start the 60s reminder checker once (called from chat path)."""
    global _started
    if _started:
        return
    _started = True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _started = False
        return
    loop.create_task(_reminder_loop())


async def _reminder_loop():
    while True:
        try:
            for r in db.due_reminders():
                to = os.getenv("GMAIL_USER", "")
                trip = db.get_trip_row(r.get("trip_id", ""))
                subj = f"Reminder: {trip.get('title', 'your trip')}" if trip else "TripPilot reminder"
                res = _smtp_send(to, subj, r.get("message", "")) if to else "EMAIL_NOT_CONFIGURED"
                if not str(res).startswith("EMAIL_NOT_CONFIGURED"):
                    db.mark_reminder_sent(int(r["id"]))
        except Exception as e:
            print(f"[reminders] {e}")
        await asyncio.sleep(60)
