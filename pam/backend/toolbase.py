"""Shared registry for Bloo tools/hooks/evals. No FastAPI, no LangChain imports here
so normal tool modules can import it without cycles (main.py imports from here)."""
from __future__ import annotations

import inspect
import time
from typing import Any, Callable, Dict, List, Optional

_BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

_POOL = None  # shared requests.Session: keep-alive kills the ~10s TLS handshake per call


def _pool():
    """Process-wide pooled session (thread-safe pool). First call pays TLS,
    repeat calls to the same host reuse the connection (~1s not ~11s)."""
    global _POOL
    if _POOL is None:
        import requests
        from requests.adapters import HTTPAdapter
        s = requests.Session()
        # Descriptive UA per the Wikimedia User-Agent policy (bare UAs get 429s sooner).
        s.headers.update({"User-Agent": "TripPilot/1.0 (personal travel-planner prototype; python-requests)"})
        ad = HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=0)
        s.mount("https://", ad)
        s.mount("http://", ad)
        _POOL = s
    return _POOL


_GUARD_CACHE: Dict[str, float] = {}  # host -> guard-pass expiry
_GUARD_TTL = 300  # re-resolve every 5 min (DNS rebinding window)


def _guard_host(url: str) -> str:
    """SSRF guard: resolve host, block private/loopback/link-local/multicast.
    Returns hostname. Raises ValueError when blocked/unresolvable.
    Pass verdicts are cached 5 min — raw DNS here costs ~5s per lookup."""
    import socket
    import ipaddress
    import urllib.parse
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        raise ValueError("bad url")
    now = time.time()
    if _GUARD_CACHE.get(host, 0) > now:
        return host
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        raise ValueError(f"cannot resolve {host}")
    for info in infos:
        a = ipaddress.ip_address(info[4][0])
        # NOTE: is_reserved deliberately NOT blocked: on DNS64/NAT64 networks
        # legit hosts (e.g. api.open-meteo.com) also resolve to the 64:ff9b::/96
        # translation prefix, which Python flags reserved. Connection attempts
        # to unroutable ranges fail closed anyway.
        if (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast
                or a.is_unspecified):
            raise ValueError(f"blocked host {host}")
    _GUARD_CACHE[host] = now + _GUARD_TTL
    return host

_GEOCODE_CACHE: Dict[str, Any] = {}
_GEOCODE_AT: Dict[str, float] = {}
GEOCODE_TTL = 3600

# Travel names that aren't cities in Open-Meteo (states/regions) or resolve to the
# wrong namesake first: "Goa" → Genoa (IT), "Manali" → a Tamil Nadu village.
_GEO_ALIASES: Dict[str, tuple] = {
    "goa": ("Panjim", "Goa"), "north goa": ("Mapusa", "Goa"), "south goa": ("Margao", "Goa"),
    "baga": ("Calangute", "Goa"), "calangute": ("Calangute", "Goa"),
    "manali": ("Manali", "Himachal Pradesh"), "pondicherry": ("Puducherry", ""),
    "pondy": ("Puducherry", ""), "coorg": ("Madikeri", "Karnataka"), "ooty": ("Ooty", "Tamil Nadu"),
    "kashmir": ("Srinagar", ""), "ladakh": ("Leh", ""), "kerala": ("Kochi", "Kerala"),
    "andaman": ("Port Blair", ""), "rajasthan": ("Jaipur", "Rajasthan"),
}


def _pick_place(results: List[Dict[str, Any]], hint: str) -> Dict[str, Any]:
    """Hint ("Rajasthan", "France") match → India (biggest) → first result."""
    h = hint.strip().lower()
    if h:
        for r in results:
            if h in {str(r.get("admin1", "")).lower(), str(r.get("country", "")).lower(),
                     str(r.get("country_code", "")).lower()}:
                return r
    india = [r for r in results if r.get("country_code") == "IN"]
    if india:
        return max(india, key=lambda r: r.get("population") or 0)
    return results[0]


def cached_geocode(city: str) -> Dict[str, Any]:
    """Shared Open-Meteo geocode with 1h cache (one slow ~11s lookup per city).
    India-first (INR travel planner); "City, State/Country" hints are honoured."""
    import json
    import urllib.parse
    key = (city or "").strip().lower()
    now = time.time()
    if key in _GEOCODE_CACHE and now - _GEOCODE_AT.get(key, 0) < GEOCODE_TTL:
        return _GEOCODE_CACHE[key]
    name, _, hint = (city or "").partition(",")
    name, hint = name.strip(), hint.strip()
    alias = _GEO_ALIASES.get(name.lower())
    if alias:
        name, hint = alias[0], hint or alias[1]
    d = json.loads(safe_get(
        "https://geocoding-api.open-meteo.com/v1/search?name="
        + urllib.parse.quote(name) + "&count=10").decode())
    if not d.get("results"):
        raise ValueError(f"City not found: {city}")
    _GEOCODE_CACHE[key] = _pick_place(d["results"], hint)
    _GEOCODE_AT[key] = now
    return _GEOCODE_CACHE[key]


_RESULT_CACHE: Dict[Any, Any] = {}


def cache_result(ttl: int = 1800):
    """Memoize idempotent READ tools (shared across modules/threads in-process).
    Only successful dict results (no 'error' key) are cached. NEVER apply to
    action tools (save/email/book/...) — those must always execute."""
    import copy
    import functools
    import json as _json

    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            try:
                key = (fn.__name__, _json.dumps([a, k], sort_keys=True, default=str))
            except Exception:
                return fn(*a, **k)
            now = time.time()
            hit = _RESULT_CACHE.get(key)
            if hit is not None and now - hit[0] < ttl:
                return copy.deepcopy(hit[1])
            val = fn(*a, **k)
            if isinstance(val, dict) and not val.get("error"):
                _RESULT_CACHE[key] = (now, copy.deepcopy(val))
            return val
        return wrap
    return deco


def clear_result_cache() -> None:
    _RESULT_CACHE.clear()


def safe_get(url: str, timeout: int = 10, headers: Optional[Dict[str, str]] = None) -> bytes:
    """Fetch a URL with SSRF guard (see _guard_host). Pooled keep-alive session
    so repeat calls to the same host skip the ~10s TLS handshake."""
    _guard_host(url)
    try:
        r = _pool().get(url, headers=headers or None, timeout=timeout)
        r.raise_for_status()
        return r.content
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"fetch failed: {e}") from e

def safe_post(url: str, body: Any, headers: Optional[Dict[str, str]] = None,
              timeout: int = 10) -> bytes:
    """POST with the same SSRF guard as safe_get (pooled session)."""
    import json as _json
    _guard_host(url)
    try:
        r = _pool().post(url, data=_json.dumps(body), headers=headers or None,
                         timeout=timeout)
        r.raise_for_status()
        return r.content
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"post failed: {e}") from e


class HookRegistry:
    """Skill/hook extensibility: register pre/post listeners for every tool call."""
    def __init__(self):
        self.pre_hooks: List[Callable] = []
        self.post_hooks: List[Callable] = []
        self.eval_hooks: List[Callable] = []

    def pre(self, fn: Callable):
        self.pre_hooks.append(fn)
        return fn

    def post(self, fn: Callable):
        self.post_hooks.append(fn)
        return fn

    def on_eval(self, fn: Callable):
        self.eval_hooks.append(fn)
        return fn


hooks = HookRegistry()
TOOLS: Dict[str, Dict[str, Any]] = {}
TOOL_FILES: Dict[str, str] = {}  # tool name → "built-in" or module path
EVALS: Dict[str, Dict[str, Any]] = {}  # name → {"fn": scorer(trace)->number, "file": ...}


RISKS = ("read", "write", "external_send", "booking", "destructive")


def register_tool(name: Optional[str] = None, description: str = "", risk: str = "read",
                  idempotent: bool = False, timeout: float = 30.0):
    """Register a tool with its contract (harness catalog: Tool contract):
    risk      read | write | external_send | booking | destructive (decides what asks, per mode)
    idempotent  a repeat call with the same arguments in one chat replays the first result
    timeout   seconds before the call is abandoned"""
    if risk not in RISKS:
        raise ValueError(f"risk must be one of {RISKS}")

    def deco(fn: Callable):
        tname = name or fn.__name__
        TOOLS[tname] = {"fn": fn, "description": description or (fn.__doc__ or ""),
                        "signature": str(inspect.signature(fn)),
                        "risk": risk, "idempotent": idempotent, "timeout": timeout}
        TOOL_FILES.setdefault(tname, "built-in")
        from agent.permissions import RISK_TIERS
        if risk == "read":
            RISK_TIERS.pop(tname, None)
        else:
            RISK_TIERS[tname] = risk
        return fn
    return deco


def register_eval(name: Optional[str] = None):
    """Eval scorer plugin: fn(trace_dict) -> 0..1. Auto-runs every run."""
    def deco(fn: Callable):
        ename = name or fn.__name__
        EVALS[ename] = {"fn": fn, "file": "built-in"}
        return fn
    return deco


def run_eval_scorers(trace: Dict[str, Any]) -> Dict[str, float]:
    scores: Dict[str, float] = {}
    for name, spec in EVALS.items():
        try:
            v = spec["fn"](trace)
            scores[name] = round(float(v), 3) if isinstance(v, (int, float)) else 0.0
        except Exception as e:
            print(f"[eval-err] {name}: {e}")
    return scores


TOOL_TIMEOUT = 30  # no single tool may hang the trip longer than this
MAX_AGENT_TOOLS = 4  # hard budget: max 4 tool executions per agent run
MAX_RUN_SOURCES = 4  # hard budget: max 4 source chips shown per run


async def execute_tool(tool_name: str, args: Dict[str, Any]) -> tuple:
    """Run one registered tool with pre/post hooks. Sync tools run in a worker
    thread so the event loop never blocks. Hard 30s cap: a hung upstream
    (Overpass 504s) returns an error instead of eating the whole budget."""
    import asyncio
    for h in hooks.pre_hooks:
        try:
            r = h(tool_name, args)
            if inspect.isawaitable(r):
                await r
        except Exception as e:
            print(f"[hook-pre-err] {e}")
    t0 = time.time()
    err = None
    try:
        fn = TOOLS[tool_name]["fn"]

        async def _run():
            # run sync tools in a worker thread → event loop never blocks (10s+ web lookups)
            if args:
                res = await asyncio.to_thread(fn, **args)
            else:
                res = await asyncio.to_thread(fn)
            if inspect.isawaitable(res):
                res = await res
            return res

        res = await asyncio.wait_for(_run(), timeout=TOOL_TIMEOUT)
    except asyncio.TimeoutError:
        res, err = f"Tool error: {tool_name} timed out after {TOOL_TIMEOUT}s", "timeout"
    except Exception as e:
        res, err = f"Tool error: {e}", str(e)
    latency = (time.time() - t0) * 1000
    if err is None:
        from agent.guardrails import sanitize_tool_result
        res, _ = sanitize_tool_result(tool_name, res)
    for h in hooks.post_hooks:
        try:
            r = h(tool_name, res, latency)
            if inspect.isawaitable(r):
                await r
        except Exception as e:
            print(f"[hook-post-err] {e}")
    return res, latency, err
