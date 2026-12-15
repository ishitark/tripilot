"""Process-wide DNS cache + IPv4 preference.

Why: on this machine the first resolver in /etc/resolv.conf doesn't answer, so
every getaddrinfo() waits 5 s before falling back (10 s when A and AAAA are both
asked). Each tool request and each LLM call paid that, which made a trip plan
take ~50 s. Caching the answer per host makes only the first lookup slow, and
warming the hosts we always use at startup hides even that.

IPv6 is unreachable here, so when a host has IPv4 addresses only those are kept
(avoids a failed v6 connect attempt first). Install once, before HTTP clients.
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Any, Dict, Tuple

TTL_S = 600
_orig_getaddrinfo = socket.getaddrinfo
_cache: Dict[Tuple[Any, ...], Tuple[float, list]] = {}
_lock = threading.Lock()
_installed = False

# Hosts every trip touches (providers, LLMs, tracing) — resolved in the background at startup.
WARM_HOSTS = [
    "api.open-meteo.com", "geocoding-api.open-meteo.com", "archive-api.open-meteo.com",
    "en.wikivoyage.org", "en.wikipedia.org", "overpass-api.de", "router.project-osrm.org",
    "generativelanguage.googleapis.com", "us.cloud.langfuse.com", "google.serper.dev",
    "api.duckduckgo.com", "api.cohere.ai", "api.cohere.com", "api.groq.com", "openrouter.ai",
    "open.er-api.com", "www.google.com",
]


def _prefer_v4(infos: list) -> list:
    v4 = [i for i in infos if i[0] == socket.AF_INET]
    return v4 or infos


def _with_port(infos: list, port: Any) -> list:
    try:
        p = int(port) if port is not None else 0
    except (TypeError, ValueError):
        return infos
    return [(f, t, pr, cn, (sa[0], p, *sa[2:])) for f, t, pr, cn, sa in infos]


def _cached_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if not isinstance(host, (str, bytes)) or not host or host in ("localhost", b"localhost"):
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    h = host.decode() if isinstance(host, bytes) else host
    if h.replace(".", "").isdigit() or ":" in h:  # literal IPs: nothing to resolve
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    # One lookup per host (all families/types), then filter per call — callers
    # differ (urllib3 asks AF_INET, asyncio AF_UNSPEC) and must all hit the cache.
    key = h.lower()
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
    if not hit or now - hit[0] >= TTL_S:
        infos = _orig_getaddrinfo(host, None, 0, 0, 0, 0)
        hit = (now, infos)
        with _lock:
            _cache[key] = hit
    out = [i for i in hit[1]
           if (not family or i[0] == family) and (not type or i[1] == type) and (not proto or i[2] == proto)]
    if not out:  # unusual request shape: ask the system directly
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    return _with_port(_prefer_v4(out), port)


def install(warm: bool = True) -> None:
    global _installed
    if _installed:
        return
    socket.getaddrinfo = _cached_getaddrinfo
    _installed = True
    if warm:
        def _warm(h: str) -> None:
            try:
                # The shape requests/httpx/asyncio ask for.
                socket.getaddrinfo(h, 443, 0, socket.SOCK_STREAM)
            except Exception:
                pass
        for h in WARM_HOSTS:
            threading.Thread(target=_warm, args=(h,), daemon=True).start()


def stats() -> Dict[str, int]:
    with _lock:
        return {"cached_hosts": len({k[0] for k in _cache})}
