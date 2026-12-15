"""Background, scheduled and event-triggered runs (harness catalog: Background runs,
Schedules, Event triggers, Run monitor, Notifications, Async approval).

Pure helpers: cron parsing and next-run maths, trigger config, notification text.
Execution and storage live in main.py / tools/db.py.

Cron: five fields "minute hour day-of-month month day-of-week" in the server's local
time. Each field takes *, numbers, ranges (1-5), lists (1,3,5) and steps (*/15, 9-17/2).
Day of week: 0 or 7 = Sunday. When both day fields are restricted, either may match
(standard cron).

Triggers: triggers.json maps an event name to a prompt template; POST
/api/triggers/<name> {"payload": {...}} starts a background run with $PAYLOAD (JSON)
and $<key> (top-level payload values) filled in.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
_NAMES = ["minute", "hour", "day of month", "month", "day of week"]


def _field(spec: str, lo: int, hi: int, name: str) -> Set[int]:
    out: Set[int] = set()
    for part in spec.split(","):
        m = re.fullmatch(r"(\*|\d+(?:-\d+)?)(?:/(\d+))?", part.strip())
        if not m:
            raise ValueError(f"bad {name} `{part}`")
        base, step = m.group(1), int(m.group(2) or 1)
        if step < 1:
            raise ValueError(f"bad step in {name}")
        if base == "*":
            a, b = lo, hi
        elif "-" in base:
            a, b = (int(x) for x in base.split("-"))
        else:
            a = b = int(base)
            if m.group(2):
                b = hi
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise ValueError(f"{name} out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


@dataclass
class Cron:
    expr: str
    minutes: Set[int]
    hours: Set[int]
    days: Set[int]
    months: Set[int]
    weekdays: Set[int]  # 0 = Sunday
    dom_any: bool
    dow_any: bool

    def matches_day(self, d: datetime) -> bool:
        dow = (d.weekday() + 1) % 7
        dom_ok, dow_ok = d.day in self.days, dow in self.weekdays
        if self.dom_any or self.dow_any:
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def next_after(self, after: datetime) -> datetime:
        """First matching minute strictly after `after` (same tz as `after`)."""
        t = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        horizon = after.year + 5  # every valid schedule fires within 5 years (Feb 29 in 4)
        for _ in range(4 * 366 * 24 * 60):
            if t.year > horizon:
                break
            if t.month not in self.months:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self.matches_day(t):
                t = (t + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if t.hour not in self.hours:
                t = (t + timedelta(hours=1)).replace(minute=0)
                continue
            if t.minute not in self.minutes:
                t += timedelta(minutes=1)
                continue
            return t
        raise ValueError("cron never matches")


def parse_cron(expr: str) -> Cron:
    parts = (expr or "").split()
    if len(parts) != 5:
        raise ValueError("cron needs 5 fields: minute hour day-of-month month day-of-week")
    sets = [_field(p, lo, hi, n) for p, (lo, hi), n in zip(parts, _RANGES, _NAMES)]
    wd = {d % 7 for d in sets[4]}
    c = Cron(expr, sets[0], sets[1], sets[2], sets[3], wd, parts[2] == "*", parts[4] == "*")
    c.next_after(datetime(2026, 1, 1))  # validates that it can ever fire
    return c


_DOW = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def describe(expr: str) -> str:
    """Plain-English summary for the common shapes, else the expression itself."""
    p = expr.split()
    if len(p) == 5 and p[0].isdigit() and p[1].isdigit() and p[2] == "*" and p[3] == "*":
        at = f"{int(p[1]):02d}:{int(p[0]):02d}"
        if p[4] == "*":
            return f"every day at {at}"
        if p[4].isdigit():
            return f"every {_DOW[int(p[4]) % 7]} at {at}"
        if p[4] == "1-5":
            return f"weekdays at {at}"
    return f"cron `{expr}`"


def parse_schedule_command(args: str) -> Tuple[str, str]:
    """`/schedule <5 cron fields> | <prompt>` → (cron, prompt)."""
    if "|" not in args:
        raise ValueError("use `/schedule <cron> | <what to do>`, e.g. `/schedule 0 9 * * 1 | Weather for my saved trips`")
    cron, prompt = (x.strip() for x in args.split("|", 1))
    parse_cron(cron)
    if not prompt:
        raise ValueError("say what to do after the |")
    return cron, prompt


# ------------------------------------------------------------------ triggers
def triggers_path() -> Path:
    env = os.getenv("PAM_TRIGGERS_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "triggers.json"


def load_triggers(path: Optional[Path] = None) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    p = path or triggers_path()
    if not p.exists():
        return {}, []
    try:
        data = json.loads(p.read_text()).get("triggers", {})
    except Exception as e:
        return {}, [f"{p.name} could not be read ({e})"]
    out, problems = {}, []
    for name, spec in (data or {}).items():
        if not re.fullmatch(r"[a-z0-9_.-]{1,60}", str(name)):
            problems.append(f"trigger `{name}`: use lowercase letters, digits, . _ -")
        elif not isinstance(spec, dict) or not str(spec.get("prompt", "")).strip():
            problems.append(f"trigger `{name}`: needs a `prompt`")
        else:
            out[name] = spec
    return out, problems


def render_trigger(template: str, payload: Dict[str, Any]) -> str:
    text = template.replace("$PAYLOAD", json.dumps(payload, ensure_ascii=False)[:3000])
    for k, v in payload.items():
        if isinstance(v, (str, int, float)):
            text = text.replace(f"${k}", str(v)[:500])
    return text


# ------------------------------------------------------------------ notifications
NOTIFY_TEXT = {
    "complete": "Your background trip task finished",
    "awaiting_approval": "A background trip task needs your approval",
    "awaiting_input": "A background trip task has a question for you",
    "awaiting_plan": "A background trip plan is ready for your approval",
    "error": "A background trip task failed",
    "blocked": "A background trip task was blocked by a policy hook",
    "cancelled": "A background trip task was cancelled",
}


def notification_for(status: str, prompt: str) -> str:
    head = NOTIFY_TEXT.get(status, f"A background trip task ended ({status})")
    return f"{head}: “{prompt.strip()[:80]}”"
