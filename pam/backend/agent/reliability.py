"""Failure handling (harness catalog: rate limits / overload, context overflow,
side-effect safety).

- backoff_delay(): exponential backoff with full jitter that honours a provider's
  retry-after hint, capped so a chat never hangs for minutes.
- is_overflow(): the error means the prompt no longer fits the model's window.
- IdempotencyCache: a write tool called again with identical arguments in the
  same chat returns the first result instead of acting twice (double bookings,
  duplicate emails). Keys are (thread, tool, canonical args), kept for 15 min.
Pure module: no FastAPI / LangChain imports.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import random
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

RETRY_HINTS = ("429", "RESOURCE_EXHAUSTED", "rate limit", "rate_limit", "overloaded", "UNAVAILABLE",
               "503", "502", "500 Internal", "timed out", "Timeout")
OVERFLOW_HINTS = ("context length", "context_length", "maximum context", "context window",
                  "too many tokens", "input token count", "prompt is too long", "reduce the length",
                  "exceeds the maximum")
MAX_RETRY_WAIT = 20.0


def is_retryable(err: BaseException | str) -> bool:
    s = str(err)
    return any(h.lower() in s.lower() for h in RETRY_HINTS) and not is_overflow(s)


def is_overflow(err: BaseException | str) -> bool:
    s = str(err).lower()
    return any(h in s for h in OVERFLOW_HINTS)


def retry_after(err: BaseException) -> Optional[float]:
    """Seconds the provider asked us to wait, from headers or the error text."""
    resp = getattr(err, "response", None)
    headers = getattr(resp, "headers", None) or {}
    try:
        v = headers.get("retry-after") or headers.get("Retry-After")
        if v is not None:
            return max(0.0, float(v))
    except (TypeError, ValueError):
        pass
    s = str(err)
    for rx in (r"retry[- ]?after[\"': ]+(\d+(?:\.\d+)?)", r"retryDelay[\"': ]+(\d+(?:\.\d+)?)s",
               r"retry in (\d+(?:\.\d+)?)\s*s", r"try again in (\d+(?:\.\d+)?)\s*s"):
        m = re.search(rx, s, re.I)
        if m:
            return float(m.group(1))
    return None


def backoff_delay(attempt: int, hint: Optional[float] = None, base: float = 1.5,
                  cap: float = MAX_RETRY_WAIT) -> float:
    """attempt 0, 1, 2… → seconds to wait. A provider hint wins (plus a little jitter)."""
    if hint is not None:
        return min(cap, hint + random.uniform(0, 0.5))
    return min(cap, random.uniform(0, base * (2 ** attempt)))


# --------------------------------------------------------------- idempotency
current_thread: contextvars.ContextVar[str] = contextvars.ContextVar("pam_thread", default="")


def idempotency_key(thread_id: str, tool: str, args: Dict[str, Any]) -> str:
    canon = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(f"{thread_id}\x00{tool}\x00{canon}".encode()).hexdigest()[:32]


class IdempotencyCache:
    def __init__(self, ttl: float = 900):
        self.ttl = ttl
        self._data: Dict[str, Tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            hit = self._data.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1]
            self._data.pop(key, None)
            return None

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.time(), value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


IDEMPOTENCY = IdempotencyCache()


def succeeded(result: Any) -> bool:
    if isinstance(result, str) and result.lstrip().startswith("{"):
        try:  # tool messages carry dict results as JSON text
            result = json.loads(result)
        except ValueError:
            pass
    if isinstance(result, dict):
        return not result.get("error")
    return not str(result).lower().lstrip().startswith(("tool error", "error"))


# ------------------------------------------------------------- loop detection
class LoopGuard:
    """Per run: the same tool with the same arguments a third time, or three tool
    errors in a row, means the agent is stuck. The caller stops the run and answers
    from what it found (harness catalog: Loop detection).

    Malformed calls (arguments that don't parse or fail the tool's schema) go back to
    the model as errors so it can fix them, but only `max_malformed` times per run
    (harness catalog: Malformed tool call)."""

    def __init__(self, max_repeats: int = 2, max_error_streak: int = 3, max_malformed: int = 3):
        self.max_repeats, self.max_error_streak = max_repeats, max_error_streak
        self.max_malformed = max_malformed
        self.seen: Dict[str, int] = {}
        self.error_streak = 0
        self.malformed_calls = 0

    def malformed(self, n: int = 1) -> bool:
        self.malformed_calls += n
        return self.malformed_calls >= self.max_malformed

    def call(self, tool: str, args: Any) -> bool:
        key = idempotency_key("", tool, args if isinstance(args, dict) else {"input": str(args)})
        self.seen[key] = self.seen.get(key, 0) + 1
        return self.seen[key] > self.max_repeats

    def result(self, ok: bool) -> bool:
        self.error_streak = 0 if ok else self.error_streak + 1
        return self.error_streak >= self.max_error_streak


_MALFORMED = re.compile(r"validation error|field required|missing \d+ required|unexpected keyword|"
                        r"is not a valid tool|JSONDecodeError|invalid json", re.I)


def is_malformed(error: Any) -> bool:
    """A tool error caused by the call itself (bad or missing arguments), not the upstream."""
    if type(error).__name__ in ("ValidationError", "ToolInvocationError", "JSONDecodeError"):
        return True
    return bool(_MALFORMED.search(str(error or "")))


# ------------------------------------------------------------ circuit breaker
class CircuitBreaker:
    """Per tool, across chats: after `threshold` failures in a row the tool is
    skipped for `cooldown` seconds and returns an explanation instead of calling a
    dead upstream (harness catalog: Connector or MCP down)."""

    def __init__(self, threshold: int = 3, cooldown: float = 120):
        self.threshold, self.cooldown = threshold, cooldown
        self._fails: Dict[str, int] = {}
        self._open_until: Dict[str, float] = {}
        self._lock = threading.Lock()

    def open_for(self, tool: str) -> float:
        """Seconds the circuit stays open (0 = closed). After the cooldown one call is let through."""
        with self._lock:
            left = self._open_until.get(tool, 0) - time.time()
            if left <= 0 and tool in self._open_until:
                del self._open_until[tool]
                self._fails[tool] = self.threshold - 1  # half-open: one more failure re-opens
            return max(0.0, left)

    def record(self, tool: str, ok: bool) -> None:
        with self._lock:
            if ok:
                self._fails.pop(tool, None)
                return
            self._fails[tool] = self._fails.get(tool, 0) + 1
            if self._fails[tool] >= self.threshold:
                self._open_until[tool] = time.time() + self.cooldown

    def status(self) -> Dict[str, int]:
        now = time.time()
        with self._lock:
            return {t: int(u - now) for t, u in self._open_until.items() if u > now}

    def reset(self) -> None:
        with self._lock:
            self._fails.clear()
            self._open_until.clear()


BREAKER = CircuitBreaker()


def unavailable_message(tool: str, seconds: float) -> str:
    return (f"{tool} is temporarily unavailable (it failed several times in a row; retry in about "
            f"{int(seconds)}s). Don't call it again now: tell the user this data isn't available "
            "right now and continue with what you have.")
