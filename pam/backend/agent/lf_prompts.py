"""Langfuse Prompt Management + masking for TripPilot (Phase 5).

Prompts live in Langfuse (label `production`, model settings in `config`).
Every load falls back to the hardcoded copies in agent/prompts.py, so the
agent builds fine with no keys, no network, or a missing prompt.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from agent import prompts as _hardcoded

# name -> (fallback text, model config for Prompt Management)
PROMPT_DEFS: Dict[str, Dict[str, Any]] = {
    "trip-planner-main": {
        "fallback": _hardcoded.TRIP_PLANNER_SYSTEM,
        "config": {"model": "gemini-3.5-flash-lite", "temperature": 0.4},
    },
    "destination-researcher": {
        "fallback": _hardcoded.DESTINATION_RESEARCHER,
        "config": {"model": "gemini-3.5-flash-lite", "temperature": 0.3},
    },
    "logistics-planner": {
        "fallback": _hardcoded.LOGISTICS_PLANNER,
        "config": {"model": "gemini-3.5-flash-lite", "temperature": 0.2},
    },
    "booking-agent": {
        "fallback": _hardcoded.BOOKING_AGENT,
        "config": {"model": "gemini-3.5-flash-lite", "temperature": 0.1},
    },
}

_cache: Dict[str, Tuple[str, Optional[str]]] = {}


def get_prompt_text(client: Any, name: str) -> Tuple[str, Optional[str]]:
    """(text, version). Compiled production prompt, or (fallback, None)."""
    if name in _cache:
        return _cache[name]
    fallback = PROMPT_DEFS[name]["fallback"]
    if client is None:
        _cache[name] = (fallback, None)
        return _cache[name]
    try:
        p = client.get_prompt(name, label="production", type="text",
                              fallback=fallback)
        text = p.compile()
        ver = getattr(p, "version", None)
        _cache[name] = (text if isinstance(text, str) and text else fallback,
                        str(ver) if ver is not None else None)
    except Exception:
        _cache[name] = (fallback, None)
    return _cache[name]


def load_all_prompts(client: Any) -> Tuple[Dict[str, str], Dict[str, Optional[str]]]:
    """texts keyed for factory.py (main/researcher/logistics/booking) + versions."""
    order = [("trip-planner-main", "main"), ("destination-researcher", "researcher"),
             ("logistics-planner", "logistics"), ("booking-agent", "booking")]
    texts, versions = {}, {}
    for lfname, key in order:
        t, v = get_prompt_text(client, lfname)
        texts[key], versions[lfname] = t, v
    return texts, versions


def refresh_prompts() -> None:
    _cache.clear()


# ---- masking (Langfuse mask=... redacts PII/secrets in traced I/O) ----
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_KEYVAL = re.compile(r"(?i)(api[_-]?key|token|password|passwd|secret|app[_-]?password)\s*[:=]\s*['\"]?([^\s'\",}]+)['\"]?")
_LONGTOKEN = re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9]{8,}|csk-[A-Za-z0-9_-]{8,}|"
                        r"nvap[A-Za-z0-9_-]{8,}|pk-lf-[A-Za-z0-9_-]{8,}|sk-lf-[A-Za-z0-9_-]{8,}|"
                        r"AQ\.[A-Za-z0-9._-]{8,})\b")


def _mask_str(s: str) -> str:
    s = _EMAIL.sub("[email]", s)
    s = _KEYVAL.sub(lambda m: f"{m.group(1)}=[redacted]", s)
    return _LONGTOKEN.sub("[redacted]", s)


def mask_data(*, data: Any, **kwargs: Any) -> Any:
    """MaskFunction for Langfuse(client mask=...). JSON-serializable out."""
    if isinstance(data, str):
        return _mask_str(data)
    if isinstance(data, dict):
        return {k: mask_data(data=v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_data(data=v) for v in data]
    return data


def feedback_value(score_1_5: int) -> float:
    """1-5 star -> user_feedback 0..1 (thumbs semantics: >=4 good, <=2 bad)."""
    try:
        s = int(score_1_5)
    except Exception:
        return 0.5
    if s >= 4:
        return 1.0
    if s <= 2:
        return 0.0
    return 0.5
