"""Public-demo (hosted) mode. Everything here is inert unless DEMO_MODE=1.

Gates, in order, for every request except CORS preflight, GET /api/health and GET /:
  1. DEMO_ACCESS_TOKEN  (header X-Demo-Token, or ?demo_token= for file/export links)
  2. per-IP rate limit  (DEMO_RATE_PER_MIN, DEMO_RUN_RATE_PER_HOUR for model runs)
  3. global daily caps  (DEMO_DAILY_MAX_RUNS / _TOKENS / _COST_USD, UTC day)
  4. routes that change server config or store personal data are closed (403)

Pure module: no FastAPI app import, so it is unit-testable.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Deque, Dict, Optional, Tuple

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
               "Connection": "keep-alive"}

# Model-spending routes: counted against the run rate limit and the daily caps.
RUN_PATHS = ("/api/chat", "/api/chat/resume", "/api/runs")
# Closed in demo: key/config admin, MCP, memory (stores user facts), uploads, schedules and triggers.
CLOSED_PREFIXES = ("/api/admin", "/mcp", "/api/memory", "/api/upload", "/api/schedules",
                   "/api/triggers", "/api/mcp")
# <img>/<a> links cannot send headers, so these accept the token in the query string.
QUERY_TOKEN_PREFIXES = ("/api/files/", "/api/exports/", "/api/threads/")
OPEN_PATHS = ("/api/health", "/")


def enabled() -> bool:
    return os.getenv("DEMO_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def frontend_origins() -> list:
    """CORS allow-list: only the configured frontend origin(s). Empty = no cross-origin access."""
    raw = os.getenv("DEMO_FRONTEND_ORIGIN", "")
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]


def token_ok(got: str) -> bool:
    want = os.getenv("DEMO_ACCESS_TOKEN", "")
    return bool(want) and bool(got) and hmac.compare_digest(got.encode(), want.encode())


class RateLimiter:
    """Sliding-window limiter keyed by client IP. Memory bounded by pruning idle keys."""

    def __init__(self) -> None:
        self._hits: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, bucket: str, ip: str, limit: int, window: float, now: Optional[float] = None) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits[(bucket, ip)]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 5000:  # drop idle clients
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - window]:
                    del self._hits[k]
            return True


class DailyCap:
    """Global (all visitors) run / token / cost counters that reset at 00:00 UTC."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.day = ""
        self.runs, self.tokens, self.cost = 0, 0, 0.0

    def _roll(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.day:
            self.day, self.runs, self.tokens, self.cost = today, 0, 0, 0.0

    def exceeded(self) -> Optional[str]:
        with self._lock:
            self._roll()
            if (m := _f("DEMO_DAILY_MAX_RUNS", 150)) and self.runs >= m:
                return "runs"
            if (m := _f("DEMO_DAILY_MAX_TOKENS", 1_500_000)) and self.tokens >= m:
                return "tokens"
            if (m := _f("DEMO_DAILY_MAX_COST_USD", 1.0)) and self.cost >= m:
                return "cost"
            return None

    def add_run(self) -> None:
        with self._lock:
            self._roll()
            self.runs += 1

    def add_usage(self, tokens: int = 0, cost: float = 0.0) -> None:
        with self._lock:
            self._roll()
            self.tokens += int(tokens or 0)
            self.cost += float(cost or 0.0)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._roll()
            return {"day": self.day, "runs": self.runs, "tokens": self.tokens, "cost_usd": round(self.cost, 5)}


LIMITER = RateLimiter()
DAILY = DailyCap()


def record_usage(tokens: int, cost: float = 0.0) -> None:
    """Called when a run finishes; feeds the global daily token/cost cap. No-op outside demo mode."""
    if enabled():
        DAILY.add_usage(tokens, cost)


def client_ip(request: Any) -> str:
    """Render puts the real client first in X-Forwarded-For."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check(method: str, path: str, headers: Any, query: Any, ip: str) -> Optional[Tuple[int, str]]:
    """Return (status, error) when the request must be refused, else None."""
    if method == "OPTIONS" or (method == "GET" and path in OPEN_PATHS):
        return None
    got = headers.get("x-demo-token", "")
    if not got and method == "GET" and path.startswith(QUERY_TOKEN_PREFIXES):
        got = query.get("demo_token", "")
    if not token_ok(got):
        return 401, "unauthorized"
    if any(path == p or path.startswith(p + "/") for p in CLOSED_PREFIXES):
        return 403, "disabled in the public demo"
    if not LIMITER.allow("all", ip, int(_f("DEMO_RATE_PER_MIN", 60)), 60):
        return 429, "rate limit: too many requests, slow down"
    if method == "POST" and path in RUN_PATHS:
        if not LIMITER.allow("run", ip, int(_f("DEMO_RUN_RATE_PER_HOUR", 20)), 3600):
            return 429, "rate limit: demo run limit for your IP reached, try later"
        hit = DAILY.exceeded()
        if hit:
            return 429, f"the demo's daily {hit} budget is used up; it resets at 00:00 UTC"
        DAILY.add_run()
    return None


async def with_keepalive(agen: AsyncIterator[str], interval: float = 15.0) -> AsyncIterator[str]:
    """Pass events through; emit an SSE comment when idle so proxies keep the stream open."""
    it = agen.__aiter__()
    nxt: Optional[asyncio.Future] = None
    try:
        while True:
            if nxt is None:
                nxt = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({nxt}, timeout=interval)
            if not done:
                yield ": keepalive\n\n"
                continue
            try:
                item = nxt.result()
            except StopAsyncIteration:
                nxt = None
                return
            nxt = None
            yield item
    finally:
        if nxt is not None and not nxt.done():
            nxt.cancel()
            try:
                await nxt
            except BaseException:
                pass
        aclose = getattr(it, "aclose", None)
        if aclose:
            try:
                await aclose()
            except BaseException:
                pass


def sse_response(gen: AsyncIterator[str]):
    """StreamingResponse with proxy-friendly headers; keepalive comments in demo mode."""
    from fastapi.responses import StreamingResponse
    return StreamingResponse(with_keepalive(gen, _f("DEMO_SSE_KEEPALIVE_SECONDS", 15)) if enabled() else gen,
                             media_type="text/event-stream", headers=SSE_HEADERS)


def simulated_email(to: str, subject: str = "") -> str:
    return f"SIMULATED email (demo mode): nothing was sent to {to or 'the recipient'}."


def rss_mb() -> Optional[float]:
    """Resident memory of this process in MB (Linux), for the startup log."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return None
