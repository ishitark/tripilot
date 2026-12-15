"""TripPilot rule-based travel scorers (Phase 6).

Registered via toolbase @register_eval, so they auto-run after every trace
and are sent as Langfuse scores. All return 0..1. Non-travel chats
(greetings, help) score vacuous 1.0 so they don't drag averages down.

NOTE: `has_sources` already exists (web/page threshold 1 URL); the travel
variant here is `has_two_sources` (>= 2 URLs) to avoid clobbering it.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from toolbase import register_eval

TRAVEL_HINTS = ("day", "days", "trip", "goa", "manali", "jaipur", "kerala",
                "rishikesh", "udaipur", "bali", "dubai", "bangkok", "beach",
                "hotel", "flight", "itinerary", "budget", "₹", "weather",
                "book", "email", "remind", "export", "calendar", "packing")

WEATHER_TOOLS = {"weather_forecast", "climate_typical"}
RESEARCH_TOOLS = {"destination_guide", "nearby_places", "web_lookup", "page_reader"}

ACTION_MAP = [  # (input keywords, expected tool)
    (("save", "keep it"), "save_trip"),
    (("email", "mail"), "email_itinerary"),
    (("book", "hotel"), "book_hotel"),
    (("cab", "taxi"), "book_cab"),
    (("remind",), "set_reminder"),
    (("export", "pdf"), "export_itinerary"),
    (("calendar", "ics"), "create_calendar_file"),
    (("pack",), "create_packing_list"),
    (("update", "change"), "update_trip"),
]


def _tools(trace: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [t for t in (trace.get("tools") or []) if isinstance(t, dict)]


def _used(trace: Dict[str, Any]) -> set:
    return {str(t.get("tool", "")) for t in _tools(trace)}


def _is_travel(trace: Dict[str, Any]) -> bool:
    text = f"{trace.get('input', '')} {trace.get('output', '')}".lower()
    return any(h in text for h in TRAVEL_HINTS) or bool(_used(trace) & (
        WEATHER_TOOLS | RESEARCH_TOOLS | {"save_trip", "budget_calc", "book_hotel",
                                          "book_cab", "email_itinerary", "export_itinerary"}))


def _result_ok(t: Dict[str, Any]) -> bool:
    if t.get("error"):
        return False
    r = t.get("result")
    if isinstance(r, dict) and r.get("error"):
        return False
    return True


@register_eval()
def budget_ok(trace):
    """1 when a budgeted trip has math that adds up (budget_calc ran clean)."""
    if not _is_travel(trace) or _incomplete(trace):
        return 1.0
    inp = str(trace.get("input", "") or "").lower()
    # NOTE: plain "k" substring matched "pack"/"book"/"like" — use real
    # budget signals only (₹/budget/under/Nk amounts).
    if not (any(k in inp for k in ("budget", "₹", "rs", "inr", "under"))
            or re.search(r"\b\d+\s*k\b", inp)):
        return 1.0  # no budget constraint stated
    calls = [t for t in _tools(trace) if t.get("tool") == "budget_calc"]
    if not calls:
        return 0.0
    return 1.0 if all(_result_ok(t) for t in calls) else 0.5


@register_eval()
def weather_used(trace):
    """1 when real-date weather fed the answer (tool ran + answer shows it)."""
    if not _is_travel(trace) or _incomplete(trace):
        return 1.0
    ran = bool(_used(trace) & WEATHER_TOOLS)
    out = str(trace.get("output", "") or "").lower()
    mentioned = any(k in out for k in ("weather", "rain", "°c", "degrees", "sunny",
                                       "humid", "forecast", "high ", "low "))
    if ran and mentioned:
        return 1.0
    if ran:
        return 0.5
    return 0.0 if mentioned else 0.5


@register_eval()
def days_match(trace):
    """1 when the plan covers exactly the requested number of days."""
    if not _is_travel(trace):
        return 1.0
    m = re.search(r"(\d+)\s*days?", str(trace.get("input", "") or "").lower())
    if not m:
        return 1.0
    want = int(m.group(1))
    days = {int(n) for n in re.findall(r"day\s*(\d+)", str(trace.get("output", "") or "").lower())}
    if not days:
        return 0.0
    got = max(days)
    if got == want:
        return 1.0
    return 0.5 if abs(got - want) == 1 else 0.0


def _incomplete(trace: Dict[str, Any]) -> bool:
    """Approval-paused / errored runs have no final answer — output-dependent
    scorers must not punish them (that's the approval flow working as designed)."""
    return trace.get("status") not in (None, "complete")


@register_eval()
def has_two_sources(trace):
    """1 when a researched answer cites >= 2 URLs."""
    if not _is_travel(trace):
        return 1.0
    if _incomplete(trace):
        return 1.0
    if not (_used(trace) & RESEARCH_TOOLS):
        return 1.0  # nothing researched — nothing to cite
    urls = set(re.findall(r"https?://\S+", str(trace.get("output", "") or "")))
    return 1.0 if len(urls) >= 2 else (0.5 if len(urls) == 1 else 0.0)


@register_eval()
def action_correct(trace):
    """1 when a requested action ran the right tool cleanly."""
    if _incomplete(trace):
        return 1.0
    inp = str(trace.get("input", "") or "").lower()
    wanted = [tool for keys, tool in ACTION_MAP if any(k in inp for k in keys)]
    if not wanted:
        return 1.0
    used = _used(trace)
    calls = [t for t in _tools(trace) if t.get("tool") in wanted]
    if not calls:
        return 0.0
    return 1.0 if all(_result_ok(t) for t in calls) else 0.5
