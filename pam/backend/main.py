"""
TripPilot Backend — travel-planner engine, observable via Langfuse.
- Tool registry + pre/post hooks (skill/hook extensibility)
- Sub-agent delegation with tracing
- Local JSONL tracing (no vendor lock) + optional Langfuse
- Mock LLM (₹0 demo) + real LLM (Anthropic/OpenAI/OpenRouter/Gemini)
- SSE streaming: agent_start, subagent_start/end, tool_call_start/end, text_delta, done
Run: uv run --with fastapi --with uvicorn python main.py  (or pip install -r requirements.txt)
Env (optional):
  ANTHROPIC_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY / GEMINI_API_KEY
  LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST (optional observability mirror)
  PAM_PORT (default 8101)
"""
from __future__ import annotations
import dnscache
dnscache.install()  # before any HTTP client: this host's first resolver times out (5 s/lookup)
import asyncio
import inspect
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from fastapi import UploadFile, File as FastFile
from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
TRACE_FILE = BASE_DIR / "traces.jsonl"
SKILLS_DIR = BASE_DIR / "skills"
UPLOADS_DIR = BASE_DIR / "uploads"
UPLOADS_DIR.mkdir(exist_ok=True)
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_UPLOAD_MB = 8

# ---------------------------------------------------------------- tracing
_traces: List[Dict[str, Any]] = []  # in-memory ring (last 200)

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def save_trace(trace: Dict[str, Any]):
    _traces.append(trace)
    if len(_traces) > 200:
        del _traces[0]
    try:
        with open(TRACE_FILE, "a") as f:
            f.write(json.dumps(trace) + "\n")
    except Exception:
        pass

def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)

# ------------------------------------------------- thread memory
# Every thread remembers its conversation (survives restarts via threads.json).
# Each run receives recent history → follow-ups ("it", "more", "my name?") resolve.
THREADS_FILE = BASE_DIR / "threads.json"
MAX_HISTORY = 12  # messages sent to the LLM (last ~6 turns; keeps free-tier fast)
_thread_msgs: Dict[str, List[Dict[str, str]]] = {}

def _load_thread_store():
    try:
        if THREADS_FILE.exists():
            data = json.loads(THREADS_FILE.read_text())
            if isinstance(data, dict):
                for tid, msgs in data.items():
                    if isinstance(msgs, list):
                        _thread_msgs[tid] = [m for m in msgs
                                             if isinstance(m, dict) and m.get("role") in ("user", "assistant")][-30:]
    except Exception as e:
        print(f"[pam] threads load: {e}")

def _save_thread_store():
    try:
        THREADS_FILE.write_text(json.dumps({tid: msgs[-30:] for tid, msgs in _thread_msgs.items()}))
    except Exception as e:
        print(f"[pam] threads save: {e}")

def thread_history_msgs(thread_id: str) -> List[Dict[str, str]]:
    return list(_thread_msgs.get(thread_id, []))

def thread_remember(thread_id: str, role: str, content: str):
    _thread_msgs.setdefault(thread_id, []).append({"role": role, "content": content[:4000]})
    _thread_msgs[thread_id] = _thread_msgs[thread_id][-30:]
    if len(_thread_msgs) > 200:  # LRU-ish cap: drop oldest idle thread
        for tid in list(_thread_msgs):
            if tid != thread_id:
                _thread_msgs.pop(tid, None)
                break
    _save_thread_store()

_GREETING_RE = re.compile(r"^(hi+|hello+|hey+|yo|namaste+|salaam|good\s*(morning|evening|afternoon))\W*$",
                          re.IGNORECASE)


def thread_title_for(text: str) -> Optional[str]:
    """Sidebar title for a user message. Greetings / tiny texts return None
    (keep existing title) so threads aren't named 'H' / 'hii' forever."""
    t = (text or "").strip().replace("\n", " ")
    if len(t) < 4 or _GREETING_RE.match(t):
        return None
    return t[:80]

RUNS_LOG = BASE_DIR / "runs.log"

def log_run(trace: Dict[str, Any]):
    """One JSON line per run — tail it to watch the backend live."""
    try:
        with open(RUNS_LOG, "a") as f:
            f.write(json.dumps({
                "at": trace.get("at"), "trace": trace.get("trace_id"),
                "thread": trace.get("thread_id"), "engine": trace.get("engine", "legacy"),
                "model": trace.get("llm_model"),
                "tools": [t.get("tool") for t in (trace.get("tools") or [])],
                "ms": trace.get("latency_ms"),
                "scores": (trace.get("eval") or {}).get("scores", {}),
            }) + "\n")
    except Exception:
        pass

_load_thread_store()

# Langfuse observability — the agent lives here when keys are set.
# Keys needed ONCE (free): https://cloud.langfuse.com → Settings → API Keys.
# Paste them in the app sidebar (Langfuse box) or export env vars — no terminal needed
# after that: backend saves backend/.env and activates WITHOUT restart.
DOTENV = BASE_DIR / ".env"

def _load_dotenv():
    try:
        if DOTENV.exists():
            for line in DOTENV.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
    except Exception as e:
        print(f"[pam] dotenv: {e}")

_load_dotenv()
_langfuse = None
_LF_REASON = "keys missing"
_PROMPT_VERSIONS: Dict[str, Optional[str]] = {}

try:
    from agent.lf_prompts import mask_data as _lf_mask
except Exception:
    def _lf_mask(*, data, **kw):
        return data

def _save_dotenv(pairs: Dict[str, str]):
    """Merge keys into backend/.env + os.environ (live, no restart)."""
    for k, v in pairs.items():
        if "\r" in k or "\n" in k or "\r" in v or "\n" in v:
            raise ValueError(f"newline in .env value for {k}")
    lines = []
    if DOTENV.exists():
        for line in DOTENV.read_text().splitlines():
            if not any(line.strip().startswith(k + "=") for k in pairs):
                lines.append(line)
    for k, v in pairs.items():
        lines.append(f"{k}={v}")
        os.environ[k] = v
    DOTENV.write_text("\n".join(lines) + "\n")
    try:
        os.chmod(DOTENV, 0o600)
    except Exception:
        pass

def init_langfuse() -> bool:
    """(Re-)connect Langfuse from env. Returns True when live. Safe to call anytime."""
    global _langfuse, _LF_REASON
    _langfuse, _LF_REASON = None, "keys missing"
    if os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"):
        try:
            from langfuse import Langfuse  # type: ignore
            host = (os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL")
                    or "https://cloud.langfuse.com")
            _langfuse = Langfuse(
                public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
                secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
                host=host,
                mask=_lf_mask,
            )
            _LF_REASON = "connected"
        except Exception as e:
            _LF_REASON = str(e)[:100]
            print(f"[pam] langfuse disabled: {e}")
    print(f"[pam] langfuse: {_LF_REASON}")
    return _langfuse is not None

init_langfuse()

def lf_trace(name: str, user_id: str, **kw):
    """v4 manual trace handle (parent for tool spans + scores). None when unconfigured."""
    if _langfuse is None:
        return None
    try:
        from langfuse.types import TraceContext  # type: ignore
        tid = _langfuse.create_trace_id()
        _langfuse.start_observation(
            trace_context=TraceContext(trace_id=tid),
            name=name, as_type="agent",
            input=kw.get("input"), metadata={**(kw.get("metadata", {}) or {}), "user_id": user_id})
        return _LFTrace(_langfuse, tid)
    except Exception as e:
        print(f"[lf-err] trace: {e}")
        return None

class _LFTrace:
    """Thin v4 adapter so existing call sites keep working."""
    def __init__(self, client, trace_id: str):
        self._c, self.trace_id = client, trace_id

    def _ctx(self):
        from langfuse.types import TraceContext  # type: ignore
        return TraceContext(trace_id=self.trace_id)

    def span(self, name: str, **kw):
        try:
            return self._c.start_observation(trace_context=self._ctx(), name=name, as_type="span",
                                              input=kw.get("input"))
        except Exception:
            return None

    def generation(self, **kw):
        try:
            u = kw.get("usage", {}) or {}
            return self._c.start_observation(
                trace_context=self._ctx(), name=kw.get("name", "generation"), as_type="generation",
                model=kw.get("model"), input=kw.get("input"), output=kw.get("output"),
                usage_details={"input": u.get("input", 0), "output": u.get("output", 0)})
        except Exception:
            return None

    def score(self, **kw):
        try:
            self._c.create_score(trace_id=kw.get("trace_id") or self.trace_id,
                                 name=kw.get("name", "score"),
                                 value=kw.get("value", 0),
                                 comment=kw.get("comment"))
        except Exception as e:
            print(f"[lf-err] score: {e}")

    def score_all(self, scores: Dict[str, float], trace_id: Optional[str] = None):
        for name, value in (scores or {}).items():
            if isinstance(value, (int, float)):
                self.score(name=name, value=float(value), trace_id=trace_id)

    def update(self, **kw):
        return None  # v4: observations immutable-ish; output already on spans

def lf_span(trace, name: str, **kw):
    if trace is None:
        return None
    try:
        return trace.span(name=name, **kw)
    except Exception:
        return None

def lf_end(span, **kw):
    try:
        if span is not None:
            if hasattr(span, "end"):
                span.end(output=kw.get("output"))
            elif hasattr(span, "update"):
                span.update(output=kw.get("output"))
    except Exception:
        pass

# ------------------------------------------------------- tool/hook registry
# (lives in toolbase.py so plain tool modules can import it without cycles)
from toolbase import (HookRegistry, TOOLS, TOOL_FILES, EVALS, hooks,
                      register_tool, register_eval, run_eval_scorers, execute_tool,
                      safe_get, safe_post, _BROWSER_UA, MAX_AGENT_TOOLS, MAX_RUN_SOURCES)
import tools  # noqa: F401  (travel tool package: registers weather/places/money/trips/exports/actions)
from agent import guardrails as _guard
from agent import budgets as _budgets
from agent import permissions as _perms
from agent import reliability as _rel
from agent import ask as _ask
from agent import commands as _cmds
from agent import skills as _skills
from agent import plan_mode as _plan
from agent import hooks as _hooks
from agent import memory as _memory
from agent import settings as _settings
from agent import snapshot as _snap
from agent import styles as _styles
from agent import middleware as _mw
from agent import mcp_bridge as _mcpb
from agent import runs as _runs
from agent import models as _models
from agent import admin as _admin
from agent import md_ext as _mdx
import evals.travel  # noqa: F401  (travel scorers: budget_ok/weather_used/days_match/has_two_sources/action_correct)

# Default observability hooks: latency + eval logging
@hooks.pre
def _log_pre(tool_name: str, args: Dict[str, Any]):
    print(f"[pre] {tool_name} {args}")

@hooks.post
def _log_post(tool_name: str, result: Any, latency_ms: float):
    r = str(result)
    print(f"[post] {tool_name} {latency_ms:.0f}ms -> {r[:120]}")

# ------------------------------------------------------------------- tools
@register_tool(description="Look up REAL travel facts on Google + Wikipedia (visa rules, transport options, opening seasons, local events at a destination). Travel topics only — off-topic searches are refused.")
def web_lookup(query: str) -> Dict[str, Any]:
    """Real web lookup for travel facts. Returns sources."""
    from agent.scope import quick_check
    d = quick_check(query)
    if d is not None and not d.in_scope:  # the agent must not become a general search engine
        return {"error": f"out of scope: TripPilot only searches travel topics ({d.reason})"}
    return _web_lookup_impl(query)

def _http_json(url: str, timeout: int = 10) -> Any:
    return json.loads(safe_get(url, timeout).decode())

_LOOKUP_CACHE: Dict[str, tuple] = {}  # query.lower() → (epoch, result); 10-min TTL
_LOOKUP_TTL = 600

def _wiki_summary(title: str) -> Optional[Dict[str, Any]]:
    import urllib.parse
    try:
        s = _http_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title)}")
        if s.get("extract"):
            return {"title": s.get("title"), "summary": s.get("extract"),
                    "url": s.get("content_urls", {}).get("desktop", {}).get("page")}
    except Exception:
        pass
    return None

def _http_html(url: str, timeout: int = 6) -> str:
    return safe_get(url, timeout, {"User-Agent": _BROWSER_UA,
                                   "Accept-Language": "en-US,en;q=0.9"}).decode("utf-8", "ignore")[:300000]

def _clean_text(h: str) -> str:
    import re, html as _html
    h = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", h, flags=re.S)
    return re.sub(r"\s+", " ", _html.unescape(h)).strip()

def _ddg_html(query: str) -> List[Dict[str, str]]:
    """DuckDuckGo organic results (Bing-powered web index, no key)."""
    import re, urllib.parse, html as _html
    try:
        html = _http_html("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query))
        out = []
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
            href, title = m.group(1), _clean_text(m.group(2))[:120]
            if "duckduckgo.com/l/?uddg=" in href:
                href = urllib.parse.unquote(href.split("uddg=", 1)[1].split("&")[0])
            elif href.startswith("//"):
                href = "https:" + href
            if not href.startswith("http") or "duckduckgo.com" in href:
                continue
            out.append({"title": _html.unescape(title), "url": href, "engine": "ddg"})
            if len(out) >= 6:
                break
        return out
    except Exception:
        return []

def _bing_html(query: str) -> List[Dict[str, str]]:
    """Bing organic results (no key)."""
    import re, urllib.parse, html as _html
    try:
        html = _http_html("https://www.bing.com/search?q=" + urllib.parse.quote(query) + "&count=8")
        out = []
        for m in re.finditer(r"<h2[^>]*>\s*<a[^>]*href=\"(https?://[^\"]+)\"[^>]*>(.*?)</a>", html, re.S):
            href, title = m.group(1), _clean_text(m.group(2))[:120]
            if any(b in href for b in ("microsoft.com", "bing.com")):
                continue
            out.append({"title": _html.unescape(title), "url": href, "engine": "bing"})
            if len(out) >= 6:
                break
        return out
    except Exception:
        return []

def _google_html(query: str) -> List[Dict[str, str]]:
    """Google organic results, best-effort (no key; may 429 on some networks)."""
    import re, urllib.parse, html as _html
    try:
        html = _http_html("https://www.google.com/search?q=" + urllib.parse.quote(query) + "&num=8&hl=en")
        if "unusual traffic" in html or "sorry/index" in html:
            return []
        out = []
        for m in re.finditer(r"<h3[^>]*>.*?</h3>", html, re.S):
            block_start = max(0, m.start() - 600)
            chunk = html[block_start:m.end()]
            am = re.search(r'href="(/url\?q=(https?[^"&]+)[^"]*|"(https?://[^"]+)")', chunk)
            if not am:
                continue
            href = urllib.parse.unquote(am.group(2) or am.group(3) or "")
            title = _clean_text(m.group(0))[:120]
            if not href.startswith("http") or "google." in href or not title:
                continue
            out.append({"title": _html.unescape(title), "url": href, "engine": "google"})
            if len(out) >= 6:
                break
        return out
    except Exception:
        return []

def _brave_html(query: str) -> List[Dict[str, str]]:
    """Brave organic results, best-effort (no key; rate-limited sometimes)."""
    import re, urllib.parse, html as _html
    try:
        html = _http_html("https://search.brave.com/search?q=" + urllib.parse.quote(query) + "&source=web")
        out = []
        for m in re.finditer(r'<a[^>]*class="[^"]*result-header[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
            href, title = m.group(1), _clean_text(m.group(2))[:120]
            if not href.startswith("http") or "brave.com" in href or not title:
                continue
            out.append({"title": _html.unescape(title), "url": href, "engine": "brave"})
            if len(out) >= 6:
                break
        if not out:
            for m in re.finditer(r'data-loc="(https?://[^"]+)"[^>]*>\s*<div[^>]*class="[^"]*snippet[^"]*"[^>]*>(.*?)</div>', html, re.S):
                out.append({"title": _html.unescape(_clean_text(m.group(2))[:120]), "url": m.group(1), "engine": "brave"})
                if len(out) >= 6:
                    break
        return out
    except Exception:
        return []

def _serper_google(query: str) -> List[Dict[str, str]]:
    """REAL Google results via Serper.dev (free 2500/mo key in CONN_SERPER_KEY)."""
    import json
    key = os.getenv("CONN_SERPER_KEY", "")
    if not key:
        return []
    try:
        raw = safe_post("https://google.serper.dev/search",
                        {"q": query, "num": 6}, {"Content-Type": "application/json", "X-API-KEY": key})
        d = json.loads(raw.decode())
        out = []
        for o in (d.get("organic") or [])[:6]:
            if o.get("link", "").startswith("http"):
                out.append({"title": (o.get("title") or "")[:120],
                            "url": o["link"],
                            "snippet": (o.get("snippet") or "")[:200],
                            "engine": "google"})
        return out
    except Exception:
        return []

def _web_lookup_impl(query: str) -> Dict[str, Any]:
    import urllib.parse
    from concurrent.futures import ThreadPoolExecutor
    key = query.strip().lower()
    hit = _LOOKUP_CACHE.get(key)
    if hit and time.time() - hit[0] < _LOOKUP_TTL:
        return hit[1]
    out: Dict[str, Any] = {"query": query, "wikipedia": [], "web": [], "instant_answer": None}
    # 1. Wikipedia full-text search → summaries IN PARALLEL (free, no key,
    #    reliable). HTML scrapers (DDG/Bing/Google/Brave) were removed: from this
    #    network they return bot-check pages (0 results) after ~10s each.
    try:
        q = urllib.parse.quote(query)
        sr = _http_json(f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=5&srprop=")
        titles = [r["title"] for r in sr.get("query", {}).get("search", [])][:3]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(_wiki_summary, t) for t in titles]
            for f in futs:
                try:
                    s = f.result(timeout=15)
                except Exception:
                    s = None
                if s:
                    out["wikipedia"].append(s)
    except Exception as e:
        out["wiki_error"] = str(e)[:120]
    # 2. REAL Google results via Serper.dev when a key is configured (fast lane).
    try:
        for r in _serper_google(query):
            out["web"].append(r)
            if len(out["web"]) >= 6:
                break
    except Exception as e:
        out["web_error"] = str(e)[:120]
    # 3. DuckDuckGo instant answer fallback (free, no key)
    if not out["wikipedia"] and not out["web"]:
        try:
            ddg = _http_json(f"https://api.duckduckgo.com/?q={urllib.parse.quote(query)}&format=json&no_html=1&skip_disambig=1")
            if ddg.get("AbstractText"):
                out["instant_answer"] = {"text": ddg["AbstractText"], "source": ddg.get("AbstractSource"),
                                         "url": ddg.get("AbstractURL")}
        except Exception as e:
            out["ddg_error"] = str(e)[:120]
    _LOOKUP_CACHE[key] = (time.time(), out)
    if len(_LOOKUP_CACHE) > 200:  # bound memory
        _LOOKUP_CACHE.pop(next(iter(_LOOKUP_CACHE)))
    return out

def _gmail_login():
    import imaplib
    user, pw = os.getenv("GMAIL_USER", ""), os.getenv("GMAIL_APP_PASSWORD", "")
    if not user or not pw:
        raise RuntimeError("Gmail not connected — add address + app password in Admin → Connectors")
    m = imaplib.IMAP4_SSL("imap.gmail.com")
    m.login(user, pw)
    return m

@register_tool(description="Send an email via Gmail (GMAIL_USER / GMAIL_APP_PASSWORD in .env). Phase 1 uses this for itinerary mail + reminders.",
               risk="external_send")
def gmail_send(to: str, subject: str, body: str) -> str:
    """Send email. Example: to='a@b.com', subject='Hi', body='...'."""
    import smtplib
    from email.mime.text import MIMEText
    if _demo.enabled():
        return _demo.simulated_email(to, subject)
    try:
        user = os.getenv("GMAIL_USER", "")
        msg = MIMEText(body)
        msg["Subject"], msg["From"], msg["To"] = subject, user, to
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
            s.login(user, os.getenv("GMAIL_APP_PASSWORD", ""))
            s.sendmail(user, [to], msg.as_string())
        return f"Sent to {to}."
    except Exception as e:
        return f"Error: {e}"[:500]

@register_tool(description="Evaluate a math expression safely (arithmetic, %, ^, sqrt, log, sin...). Use for any calculation.")
def calculator(expression: str) -> str:
    """Do math. Example: (1200*1.18)/4 + sqrt(16)."""
    import ast, math
    allowed = {k: getattr(math, k) for k in
               ("sqrt log log10 exp sin cos tan asin acos atan floor ceil fabs pow pi e tau".split())}
    allowed.update({"abs": abs, "round": round, "min": min, "max": max})
    tree = ast.parse(expression.replace("^", "**"), mode="eval")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in allowed):
            return "Error: only math functions allowed."
        if isinstance(node, (ast.Attribute, ast.Subscript, ast.Lambda, ast.NamedExpr)):
            return "Error: expression too complex."
        if isinstance(node, ast.Name) and node.id not in allowed:
            return f"Error: unknown name '{node.id}'."
    try:
        return str(eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, allowed))  # noqa: S307
    except Exception as e:
        return f"Error: {e}"

@register_tool(description="Read any web page as text (docs, articles, company sites). Use when research needs detail beyond Wikipedia.")
def page_reader(url: str) -> str:
    """Fetch a URL and return its text (first ~3000 chars)."""
    import re
    try:
        html = safe_get(url, 15, {"User-Agent": _BROWSER_UA}).decode("utf-8", "ignore")[:200000]
        text = re.sub(r"(?s)<script.*?</script>|<style.*?</style>", " ", html)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[:3000] or "Page had no readable text."
    except Exception as e:
        return f"Error: {e}"

def _get_json(url, timeout=15):
    import json, urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "RK-Agent/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

@register_tool(description="Current weather for any city (free Open-Meteo, no key).")
def weather(city: str) -> str:
    """Weather now. Example: 'Thane' or 'London'."""
    try:
        import urllib.parse
        g = _get_json("https://geocoding-api.open-meteo.com/v1/search?name="
                      + urllib.parse.quote(city) + "&count=1")
        if not g.get("results"):
            return f"City not found: {city}"
        loc = g["results"][0]
        w = _get_json(f"https://api.open-meteo.com/v1/forecast?latitude={loc['latitude']}"
                      f"&longitude={loc['longitude']}&current=temperature_2m,weather_code,wind_speed_10m")
        c = w.get("current", {})
        codes = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy",
                 51: "light drizzle", 61: "rain", 71: "snow", 80: "showers", 95: "thunderstorm"}
        return (f"{loc['name']}, {loc.get('country', '')}: {c.get('temperature_2m')}°C, "
                f"{codes.get(c.get('weather_code'), '—')}, wind {c.get('wind_speed_10m')} km/h")
    except Exception as e:
        return f"Error: {e}"

@register_tool(description="Convert money between currencies (free rates, no key).")
def currency(amount: float, from_cur: str = "USD", to_cur: str = "INR") -> str:
    """Convert. Example: 100 USD to INR."""
    try:
        r = _get_json(f"https://open.er-api.com/v6/latest/{from_cur.upper()}")
        rate = r.get("rates", {}).get(to_cur.upper())
        if not rate:
            return f"Currency not supported: {from_cur}/{to_cur}"
        return f"{amount} {from_cur.upper()} = {amount * rate:,.2f} {to_cur.upper()} (rate {rate})"
    except Exception as e:
        return f"Error: {e}"

@register_tool(description="Current date/time (used to prove user-added tools get picked up).")
def time_now() -> str:
    """What time is it right now."""
    from datetime import datetime
    return datetime.now().strftime("%A, %d %B %Y, %H:%M")

@hooks.post
def append_audit_log(tool_name, result, latency_ms):
    """Append every tool call to hooks.log (audit trail)."""
    try:
        with open("hooks.log", "a") as f:
            r = str(result)
            f.write(f"{tool_name} {latency_ms:.0f}ms :: {r[:150]}\n")
    except Exception:
        pass

@register_eval()
def fast_enough(trace):
    """1 if the run finished under 120s (deep multi-tool runs need room)."""
    return 1.0 if trace.get("latency_ms", 0) < 120000 else 0.0

@register_eval()
def used_a_tool(trace):
    """1 if the agent actually acted (called ≥1 tool) instead of only chatting."""
    return 1.0 if (trace.get("eval", {}).get("tool_count", 0) or 0) > 0 else 0.0

@register_eval()
def no_hiccup(trace):
    """1 if no provider/recursion error text leaked to the user."""
    bad = ("Provider hiccup", "Recursion limit", "Traceback", "Tool error")
    o = str(trace.get("output", "") or "")
    return 0.0 if any(b in o for b in bad) else 1.0

@register_eval()
def has_sources(trace):
    """1 if research answers cite sources (URL present when research tools ran)."""
    used = {t.get("tool", "") for t in (trace.get("tools") or [])}
    if not (used & {"web_lookup", "page_reader"}):
        return 1.0  # not a research answer — nothing to cite
    o = str(trace.get("output", "") or "")
    return 1.0 if ("http" in o or "Source" in o) else 0.0

@register_eval()
def concise(trace):
    """1 if answer ≤1800 chars, sliding to 0 past ~4800 (chat answers, not essays)."""
    n = len(str(trace.get("output", "") or ""))
    if n <= 1800:
        return 1.0
    return round(max(0.0, 1.0 - (n - 1800) / 3000.0), 3)

# ------------------------------------------------------------- skill files
def load_skills() -> List[Dict[str, Any]]:
    """Valid Agent Skills (skills/<name>/SKILL.md). Invalid files are skipped; see skill_problems()."""
    return [s.summary() for s in _skills.load_catalog()[0]]


def skill_problems() -> List[str]:
    return _skills.load_catalog()[1]

# ------------------------------------------------- deep agents engine
# Framework agent (Deep Agents) built from OUR registry: same tools, same hooks,
# same skills. Mentor-correct: Deep Agents = brain, Langfuse = observability.
try:
    from deepagents import create_deep_agent as _create_deep_agent
    from langchain_core.tools import tool as _lc_tool
    from langchain.agents.middleware import TodoListMiddleware as _TodoListMiddleware
    _DEEP_OK = True
except Exception as _deep_err:
    _create_deep_agent, _lc_tool, _TodoListMiddleware = None, None, None
    _DEEP_OK = False
    print(f"[pam] deepagents unavailable, legacy loop only: {_deep_err}")

_LC_TOOLS_CACHE: List[Any] = []

def _run_sync_hooks(kind: str, *a):
    for h in (hooks.pre_hooks if kind == "pre" else hooks.post_hooks):
        try:
            h(*a)
        except Exception as e:
            print(f"[hook-{kind}-err] {e}")

# Registered but NOT given to the agent: generic capabilities that would turn a
# domain agent into a general assistant (read any URL, email anyone). Always
# denied by agent/permissions.py; permissions.json can deny more.
AGENT_EXCLUDED_TOOLS = {"page_reader", "gmail_send"}
# Side-effect tools declare idempotent=True (toolbase.register_tool): a repeat call
# with identical args in the same chat replays the first result (no double bookings
# or duplicate emails). Exports don't: re-exporting after an update builds a fresh file.
def _idempotent(name: str) -> bool:
    return bool(TOOLS.get(name, {}).get("idempotent"))


_TOOL_POOL = None


def _call_with_timeout(fn, a, k, seconds: float):
    """Run a tool with its declared timeout; None and a message when it runs over."""
    global _TOOL_POOL
    import concurrent.futures
    import contextvars
    if _TOOL_POOL is None:
        _TOOL_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="tool")
    fut = _TOOL_POOL.submit(contextvars.copy_context().run, fn, *a, **k)
    try:
        return fut.result(timeout=seconds), None
    except concurrent.futures.TimeoutError:
        return None, f"timed out after {seconds:.0f}s"


def lc_tools() -> List[Any]:
    """Our TOOLS (incl. plugins) as LangChain tools, wrapped with OUR pre/post hooks."""
    global _LC_TOOLS_CACHE
    pol = _perms.policy()
    agent_tools = {n: s for n, s in TOOLS.items()
                   if n not in AGENT_EXCLUDED_TOOLS and pol.decide(n) != "deny"}
    if _LC_TOOLS_CACHE and len(_LC_TOOLS_CACHE) == len(agent_tools):
        return _LC_TOOLS_CACHE
    import functools
    out = []
    for name, spec in agent_tools.items():
        fn = spec["fn"]
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapped(*a, _fn=fn, _name=name, _sig=sig, **k):
            try:
                bound = _sig.bind_partial(*a, **k)
                bound.apply_defaults()
                argmap = dict(bound.arguments)
            except Exception:
                argmap = {"args": a, **k}
            blocked = _perms.policy().check_call(_name, argmap)
            if blocked:
                return {"error": blocked}
            ikey = (_rel.idempotency_key(_rel.current_thread.get(), _name, argmap)
                    if _idempotent(_name) else None)
            if ikey:
                prev = _rel.IDEMPOTENCY.get(ikey)
                if prev is not None:
                    note = "Already done earlier in this chat with the same details; not repeated."
                    return {**prev, "_note": note} if isinstance(prev, dict) else f"{prev}\n({note})"
            down = _rel.BREAKER.open_for(_name)
            if down:
                return {"error": _rel.unavailable_message(_name, down)}
            sid = _rel.current_thread.get()
            pre = _hooks.run("PreToolUse", {"session_id": sid, "tool_name": _name, "tool_input": argmap}, _name)
            if pre.block or pre.ask or pre.stop:
                why = pre.reason or pre.stop_reason or "blocked by a hook"
                return {"error": (f"Blocked by a policy hook: {why}" if not pre.ask else
                                  f"A policy hook wants the user to confirm this first: {why}. "
                                  "Ask the user, and only retry if they agree.")}
            if pre.updated_input:
                argmap = {**argmap, **pre.updated_input}
                a, k = (), argmap
            _run_sync_hooks("pre", _name, argmap)
            t0 = time.time()
            try:
                res, late = _call_with_timeout(_fn, a, k, float(TOOLS.get(_name, {}).get("timeout") or 30))
                if late:
                    raise TimeoutError(f"{_name} {late}")
            except Exception as e:
                _rel.BREAKER.record(_name, False)
                _hooks.run("PostToolUseFailure", {"session_id": sid, "tool_name": _name,
                                                  "tool_input": argmap, "error": str(e)[:500]}, _name)
                raise
            _rel.BREAKER.record(_name, _rel.succeeded(res))
            post = _hooks.run("PostToolUse" if _rel.succeeded(res) else "PostToolUseFailure",
                              {"session_id": sid, "tool_name": _name, "tool_input": argmap,
                               "tool_response": res}, _name)
            note = "\n".join(x for x in (post.reason if post.block else "", post.context) if x)
            if note:  # hook feedback reaches the model with the result
                res = {**res, "_hook_feedback": note} if isinstance(res, dict) else f"{res}\n[hook] {note}"
            if ikey and _rel.succeeded(res):
                _rel.IDEMPOTENCY.put(ikey, res)
            _run_sync_hooks("post", _name, res, (time.time() - t0) * 1000)
            res, _ = _guard.sanitize_tool_result(_name, res)  # third-party text → data, not instructions
            return res

        desc = _admin.tool_description(name, spec["description"])  # tools.json override
        try:
            out.append(_lc_tool(description=desc)(wrapped))
        except Exception:
            from langchain_core.tools import StructuredTool
            out.append(StructuredTool.from_function(wrapped, name=name, description=desc))
    _LC_TOOLS_CACHE = out
    return out

def build_chat_model(provider: str, model: str):
    """Free-provider chat models for Deep Agents. Raises with a clear message if unusable."""
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        key = _load_key("GEMINI_API_KEY", "")
        if not key:
            raise RuntimeError("GEMINI_API_KEY missing")
        try:
            return ChatGoogleGenerativeAI(model=model, google_api_key=key, temperature=0,
                                          include_thoughts=True)
        except TypeError:
            return ChatGoogleGenerativeAI(model=model, google_api_key=key, temperature=0)
    if provider in _OAI_BASES:
        from langchain_openai import ChatOpenAI
        env_name, auth_name = _OAI_KEY[provider]
        key = _load_key(env_name, auth_name)
        if not key:
            raise RuntimeError(f"{provider} key missing — set {env_name}")
        kw: Dict[str, Any] = {"model": model, "api_key": key,
                              "base_url": _OAI_BASES[provider], "temperature": 0}
        if provider == "openrouter":
            kw["default_headers"] = {"HTTP-Referer": "http://localhost", "X-Title": "bloo-agent"}
        return ChatOpenAI(**kw)
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, api_key=_load_key("ANTHROPIC_API_KEY", ""), temperature=0)
    raise RuntimeError(f"provider '{provider}' has no Deep-Agents model wired")

_DEEP_SYSTEM = (
    "You are TripPilot, a travel planner assistant. "
    "RULES: (1) Factual questions (what is / who is / tell me about X) MUST use web_lookup "
    "— never answer from memory alone. "
    "(2) Write the FINAL answer with sources. (3) If lookup finds nothing, say so honestly. "
    "(4) Answer travel questions with real tool data (weather, places, distances, costs). "
    "Never invent prices — label estimates and explain the basis. "
    "(5) HARD RULE: call web_lookup/research at most TWICE per question — then you MUST write "
    "the FINAL answer from what you found (with honest caveats if thin). NEVER repeat an "
    "identical tool call."
)
_DEEP_RESEARCHER = (
    "You are the Research Sub-agent. Given a company or topic, call web_lookup (try 1-3 "
    "query refinements if results are thin) and return a concise fact brief WITH source URLs. "
    "Never invent facts."
)

# ------------------------------------------------------- agent topology
# Fixed for now: primary + researcher sub-agent. Phase 2 rebuilds this file
# into the trip_planner agent with interrupt_on + checkpointer.
_AGENT_CACHE: Dict[str, Any] = {}  # (provider, model) -> compiled trip agent

async def _trip_checkpointer():
    from agent.factory import get_checkpointer
    return await get_checkpointer()

def _fallback_chain() -> List[tuple]:
    """Backup models in order (settings.json `fallbackModels`; TRIP_FALLBACK_MODEL first
    when set). Ones whose provider has no key are skipped. Never wrapped with
    .with_fallbacks(): RunnableWithFallbacks breaks deepagents provider profiles."""
    specs = list(_settings.get("fallbackModels") or [])
    if os.getenv("TRIP_FALLBACK_MODEL"):
        specs.insert(0, f"openrouter/{os.getenv('TRIP_FALLBACK_MODEL')}")
    out, seen = [], set()
    for spec in specs:
        provider, _, model = str(spec).partition("/")
        if not model or (provider, model) in seen:
            continue
        seen.add((provider, model))
        prov = next((p for p in PROVIDERS if p["id"] == provider), None)
        if prov is None or (prov.get("key_env") and not _load_key(prov["key_env"], prov.get("auth_name", ""))):
            continue
        out.append((provider, model))
    return out


def _fallback_chat_model():
    """First backup model, or None (kept for callers that want one)."""
    chain = _fallback_chain()
    return chain[0] if chain else None

_PROVIDER_ERR_HINTS = ("401", "403", "429", "RESOURCE_EXHAUSTED", "overloaded",
                       "rate limit", "quota", "API key", "invalid_api_key", "UNAVAILABLE")

def build_deep_agent(provider: str, model: str):
    """TripPilot agent (cached by model key; prompts from Langfuse production)."""
    if not _DEEP_OK:
        raise RuntimeError("deepagents package not installed")
    from agent.factory import build_trip_agent
    texts, versions = _trip_prompts()
    return build_trip_agent(
        _primary_chat_model(provider, model), lc_tools(), None, texts)

async def build_trip_agent_cached(provider: str, model: str, mode: Optional[str] = None, snap=None):
    """Build once per (provider, model, mode, session snapshot); reuse across chats.
    Checkpointer shared, so a chat can switch between the normal and the plan-mode graph.
    With a snapshot, the graph is built from that chat's frozen config (agent/snapshot.py)."""
    with _snap.use(snap):
        mode = _perms.resolve_mode(mode)
    key = f"{provider}/{model}/{mode}" + (f"@{snap.id}" if snap else "")
    if key not in _AGENT_CACHE:
        from agent.factory import build_trip_agent
        with _snap.use(snap):
            chat = _primary_chat_model(provider, model)
            cp = await _trip_checkpointer()
            texts, versions = _trip_prompts()
            tools = lc_tools() + await _mcp_client_tools()
            if snap is not None:
                tools = _snapshot_tools(tools, snap)
                md_agents = [a for a in snap.md_agents]
            else:
                md_agents, _ = _mdx.load_agents({t.name for t in tools})
            sub_models = {}
            wanted = {sub: _models.agent_model(sub, (provider, model))
                      for sub in ("destination_researcher", "logistics_planner", "booking_agent")}
            wanted.update({a["name"]: _models.resolve(a["model"], (provider, model)) for a in md_agents})
            for sub, (p, m) in wanted.items():
                if (p, m) != (provider, model):
                    try:
                        sub_models[sub] = build_chat_model(p, m)
                    except Exception as e:
                        print(f"[models] {sub}: {p}/{m} unavailable, inheriting: {e}")
            _AGENT_CACHE[key] = build_trip_agent(chat, tools, cp, texts, mode=mode, agent_models=sub_models,
                                                 md_agents=md_agents)
    return _AGENT_CACHE[key]


def _snapshot_tools(tools: List[Any], snap) -> List[Any]:
    """The live tools a snapshot knew, with the descriptions it froze. MCP tools follow
    the snapshot's server list (a server added later doesn't reach older chats)."""
    out = []
    for t in tools:
        if t.name.startswith("mcp__"):
            if t.name.split("__")[1] in snap.mcp_servers:
                out.append(t)
            continue
        if t.name not in snap.tools:
            continue
        if t.description != snap.tools[t.name]:
            try:
                t = t.model_copy(update={"description": snap.tools[t.name]})
            except Exception:
                pass
        out.append(t)
    return out


def _row_mode(r: Dict[str, Any]) -> str:
    """Mode in force for a thread row (its choice, else its snapshot's default mode)."""
    with _snap.use(_snap.load(r.get("snapshot_id") or "")):
        return _perms.resolve_mode(r.get("mode") if r.get("mode_set") else None)


def _thread_mode(thread_id: str) -> str:
    """The mode in force for a chat: its own choice, else the default mode (settings.json,
    as frozen in its snapshot), with autonomous falling back to default when an admin
    turned it off."""
    try:
        from tools import db as _db
        chosen = _db.thread_mode(thread_id)
        frozen = _snap.active.get() or _snap.load(_db.thread_snapshot(thread_id) or "")
    except Exception:
        chosen, frozen = None, None
    with _snap.use(frozen):
        return _perms.resolve_mode(chosen)


async def _capture_snapshot():
    """Snapshot the live config (agent/snapshot.py)."""
    with _snap.use(None):
        texts, versions = _trip_prompts()
        tools = lc_tools() + await _mcp_client_tools()
        md_agents, _ = _mdx.load_agents({t.name for t in tools})
        rules, _src, _probs = _perms.read_rules()
        live = _settings.live()
        return _snap.freeze(
            settings=live.data, permissions=rules, hooks=_hooks.read_file(),
            prompts=texts, prompt_versions=versions,
            tools={t.name: t.description for t in tools if not t.name.startswith("mcp__")},
            md_agents=md_agents, mcp_servers=list((_MCP_STATUS or {}).get("servers", {})),
            skills_dir=_skills.live_skills_dir())


async def _session_snapshot(thread_id: str):
    """The snapshot this chat runs on; captured on its first use. None when snapshots
    are off (settings.sessionSnapshot = false) or for internal callers without a chat."""
    if not thread_id or not _settings.live().get("sessionSnapshot", True):
        return None
    from tools import db as _db
    snap = _snap.load(_db.thread_snapshot(thread_id) or "")
    if snap is None:
        snap = await _capture_snapshot()
        _db.set_thread_snapshot(thread_id, snap.id)
    return snap


async def _agent_for(thread_id: str, provider: str, model: str, mode: Optional[str] = None):
    """The graph for one chat: its session snapshot and mode. Also makes the snapshot the
    active config for the rest of this request (policy, hooks, budgets, skills)."""
    snap = await _session_snapshot(thread_id)
    _snap.active.set(snap)
    return await build_trip_agent_cached(provider, model, mode or _thread_mode(thread_id), snap)


async def refresh_snapshot(thread_id: str) -> Dict[str, Any]:
    """Move a chat to the current config. The conversation itself is kept."""
    from tools import db as _db
    old = _snap.load(_db.thread_snapshot(thread_id) or "")
    new = await _capture_snapshot()
    _db.set_thread_snapshot(thread_id, new.id)
    return {"ok": True, "thread_id": thread_id, "old": old.id if old else "", "new": new.id,
            "changes": _snap.diff(old, new) if old else []}


def _trip_prompts():
    """Langfuse production prompts (fallback = hardcoded); records versions.
    The answer-style contract (agent.prompts.ANSWER_STYLE) is appended in code so
    the UI's place chips / day cards work with either prompt source."""
    global _PROMPT_VERSIONS
    frozen = _snap.active.get()
    if frozen is not None:  # a chat's session snapshot: the texts it started with
        return dict(frozen.prompts), dict(frozen.prompt_versions)
    from agent import prompts as _prompts
    try:
        from agent.lf_prompts import load_all_prompts
        texts, versions = load_all_prompts(_langfuse)
        _PROMPT_VERSIONS = versions
    except Exception:
        texts, versions = ({"main": _prompts.TRIP_PLANNER_SYSTEM, "researcher": _prompts.DESTINATION_RESEARCHER,
                            "logistics": _prompts.LOGISTICS_PLANNER, "booking": _prompts.BOOKING_AGENT}, {})
    # Local overrides (prompts/<key>.md, edited with `trippilot prompt edit --local`) win.
    for k in list(texts):
        local = _admin.prompt_override(k)
        if local:
            texts[k], versions = local.strip(), {**versions, _admin.PROMPT_KEYS[k]: "local"}
    _PROMPT_VERSIONS = versions
    # The base prompt's own "FINAL ANSWER FORMAT" (weather strip, budget table, sources
    # list) contradicts the style the UI renders; small models follow the first one.
    base = re.sub(r"FINAL ANSWER FORMAT.*?(?=\n\n[A-Z][A-Z ]{6,}|\Z)", "", texts["main"], flags=re.S).rstrip()
    texts = {**texts, "main": f"{base}\n\n{_prompts.ANSWER_STYLE}"}
    # Safety rule goes in code, not Langfuse, so a prompt edit can't drop it.
    texts = {k: f"{v}\n\n{_guard.UNTRUSTED_RULE}" for k, v in texts.items()}
    texts["main"] = f"{texts['main']}\n\n{_ask.ASK_RULE}\n\n{_memory.MEMORY_RULE}"
    style_name = _settings.get("outputStyle", "default")
    style = _styles.instruction(style_name)
    if style is None:
        print(f"[styles] outputStyle `{style_name}` not found; using default")
    elif style:
        texts["main"] = f"{texts['main']}\n\nOUTPUT STYLE ({style_name}):\n{style}"
    # House rules (memory/AGENTS.md) live in the system prompt, so an edit reaches every
    # chat on its next message (Deep Agents' memory middleware cached them per chat).
    house = _admin.read_instructions().strip()
    if house:
        texts["main"] = f"{texts['main']}\n\nHOUSE RULES (AGENTS.md):\n{house}"
    return texts, versions

def _primary_chat_model(provider: str, model: str):
    # NOTE: no .with_fallbacks() wrapper — it breaks deepagents provider profiles.
    # Fallback is a single retry with a different model (see dispatcher).
    return build_chat_model(provider, model)

def lf_langchain_handler():
    """Langfuse callback for Deep Agents — EVERYTHING auto-traced. None when keys missing."""
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return None
    try:
        from langfuse.langchain import CallbackHandler
        return CallbackHandler()
    except Exception as e:
        print(f"[lf-err] langchain handler: {e}")
        return None
# All working FREE API models (verified live, Oct 2026). No local model.
# Keys resolve ENV → opencode auth.json (user's own keys, server-side only, never logged).
DEFAULT_PROVIDER = _settings.default_model()[0]
DEFAULT_MODEL = _settings.default_model()[1]

def _load_key(env_name: str, auth_name: str) -> str:
    if os.getenv(env_name):
        return os.getenv(env_name, "")
    try:
        auth = json.load(open(os.path.expanduser("~/.local/share/opencode/auth.json")))
        entry = auth.get(auth_name, {})
        if isinstance(entry, dict) and entry.get("key"):
            return str(entry["key"])
    except Exception:
        pass
    return ""

# verified = probe returned a real completion. Others are tryable (quota/key dependent).
PROVIDERS: List[Dict[str, Any]] = [
    {"id": "gemini", "label": "Google Gemini (free tier)", "key_env": "GEMINI_API_KEY", "auth_name": "",
     "models": [{"id": "gemini-3.5-flash-lite", "label": "Flash-Lite 3.5 — fastest free (~6s)", "verified": True},
                {"id": "gemini-3.5-flash", "label": "Flash 3.5 (~22s)", "verified": True}]},
    {"id": "cohere", "label": "Cohere trial (1000 calls/mo)", "key_env": "COHERE_API_KEY", "auth_name": "cohere",
     "models": [{"id": "command-a-03-2025", "label": "Command A (~6s)", "verified": True},
                {"id": "command-r-plus-08-2024", "label": "Command R+ (~6s)", "verified": True},
                {"id": "command-r7b-12-2024", "label": "Command R7B fast (~6s)", "verified": True},
                {"id": "north-mini-code-1-0", "label": "North Mini Code (trial)", "verified": False}]},
    {"id": "openrouter", "label": "OpenRouter (free :free models)", "key_env": "OPENROUTER_API_KEY", "auth_name": "openrouter",
     "models": [{"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "label": "Nemotron 30B reasoning (~6s)", "verified": True},
                {"id": "apodex/apodex-1.1-mini:free", "label": "Apodex Mini (free)", "verified": True},
                {"id": "cohere/north-mini-code:free", "label": "North Mini Code (free)", "verified": True},
                {"id": "liquid/lfm-2.5-2.6b:free", "label": "Liquid LFM 2.5 (free)", "verified": True},
                {"id": "google/gemma-4-31b-it:free", "label": "Gemma 4 31B (free, quota-hit Oct)", "verified": False}]},
    {"id": "mistral", "label": "Mistral (free Experiment tier, rate-limited)", "key_env": "MISTRAL_API_KEY", "auth_name": "mistral",
     "models": [{"id": "ministral-8b-latest", "label": "Ministral 8B (works on free tier)", "verified": True},
                {"id": "ministral-14b-latest", "label": "Ministral 14B", "verified": False},
                {"id": "mistral-small-latest", "label": "Mistral Small (often rate-limited on free tier)", "verified": False},
                {"id": "mistral-medium-latest", "label": "Mistral Medium (often rate-limited on free tier)", "verified": False}]},
    {"id": "groq", "label": "Groq (needs valid key — stored key 403s)", "key_env": "GROQ_API_KEY", "auth_name": "groq",
     "models": [{"id": "openai/gpt-oss-20b", "label": "GPT-OSS 20B", "verified": False},
                {"id": "openai/gpt-oss-120b", "label": "GPT-OSS 120B", "verified": False}]},
    {"id": "cerebras", "label": "Cerebras (needs valid key — stored key 403s)", "key_env": "CEREBRAS_API_KEY", "auth_name": "cerebras",
     "models": [{"id": "gpt-oss-120b", "label": "GPT-OSS 120B (fastest inference)", "verified": False},
                {"id": "qwen-3-32b", "label": "Qwen 3 32B", "verified": False}]},
    {"id": "mock", "label": "Mock router (instant, no LLM)", "key_env": "", "auth_name": "",
     "models": [{"id": "mock-router", "label": "Deterministic demo router", "verified": True}]},
    {"id": "openai", "label": "OpenAI (your key, pay-as-you-go)", "key_env": "OPENAI_API_KEY", "auth_name": "",
     "models": [{"id": "gpt-4o-mini", "label": "GPT-4o mini", "verified": False},
                {"id": "gpt-4o", "label": "GPT-4o", "verified": False}]},
    {"id": "anthropic", "label": "Anthropic (your key, pay-as-you-go)", "key_env": "ANTHROPIC_API_KEY", "auth_name": "",
     "models": [{"id": "claude-sonnet-4-20250514", "label": "Sonnet 4", "verified": False},
                {"id": "claude-3-5-haiku-20241022", "label": "Haiku 3.5 (cheap)", "verified": False}]},
]

_OAI_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "cohere": "https://api.cohere.com/compatibility/v1",
    "groq": "https://api.groq.com/openai/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
}
_OAI_KEY = {"openai": ("OPENAI_API_KEY", ""), "openrouter": ("OPENROUTER_API_KEY", "openrouter"),
            "cohere": ("COHERE_API_KEY", "cohere"), "groq": ("GROQ_API_KEY", "groq"),
            "cerebras": ("CEREBRAS_API_KEY", "cerebras"), "mistral": ("MISTRAL_API_KEY", "mistral")}

def providers_status() -> List[Dict[str, Any]]:
    out = []
    for p in PROVIDERS:
        key = _load_key(p["key_env"], p["auth_name"]) if p["key_env"] else "built-in"
        out.append({"id": p["id"], "label": p["label"],
                    "configured": bool(key),
                    "models": p["models"]})
    return out

class LLMClient:
    def __init__(self, provider: Optional[str] = None, model: Optional[str] = None):
        # Dynamic: admin UI can change PAM_PROVIDER/PAM_MODEL at runtime (no restart).
        self.provider: str = provider or _settings.default_model()[0]
        self.model: str = model or _settings.default_model()[1]
        if self.provider == "mock":
            self.model = "mock-router"

    async def generate_with_tools(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        """Return {text, tool_calls, usage, model}. Mock answers follow-ups from tool results."""
        user_text = messages[-1]["content"] if messages else ""
        if self.provider == "mock":
            loop_followup = any(m.get("role") == "assistant" and str(m.get("content", "")).startswith("[round")
                                for m in messages)
            if loop_followup:
                m = self._mock_final(messages)
            else:
                m = self._mock_route(user_text)
            m.update({"usage": {"input": estimate_tokens(user_text), "output": estimate_tokens(m.get("text", ""))},
                      "model": "mock-router"})
            return m
        try:
            return await self._real_call(messages)
        except Exception as e:
            print(f"[llm] {self.provider}/{self.model} failed, mock fallback: {e}")
            m = self._mock_route(user_text)
            m.update({"usage": {"input": estimate_tokens(user_text), "output": estimate_tokens(m["text"])}, "model": "mock-fallback"})
            return m

    # -- mock router: keyword → tool plan (₹0, deterministic, demo-safe)
    def _mock_route(self, q: str) -> Dict[str, Any]:
        import re
        s = q.lower()
        # factual "what is / who is / tell me about X" → real web lookup (loop may refine)
        m = re.search(r"(?:what is|what's|who is|who's|tell me about|about)\s+(.+?)[?.!]*$", s)
        if m:
            return {"text": "", "tool_calls": [{"name": "web_lookup", "args": {"query": m.group(1).strip()}}]}
        if "weather" in s:
            m2 = re.search(r"weather(?: in| for)?\s+([A-Za-z .\-]+?)[?.!]*$", s)
            return {"text": "", "tool_calls": [{"name": "weather", "args": {"city": (m2.group(1).strip() if m2 else "Goa")}}]}
        if "__test_interrupt__" in s:
            return {"text": "", "tool_calls": [],
                    "interrupt_test": [{"tool": "book_hotel",
                                        "args": {"trip_id": "trip_test", "area": "Baga",
                                                 "check_in": "2026-10-25", "nights": 2, "guests": 2},
                                        "description": "SIMULATED booking test"}]}
        if "__test_subagent__" in s:
            return {"text": "", "tool_calls": [{"name": "web_lookup", "args": {"query": "Goa beaches"}}]}
        if "time" in s:
            return {"text": "", "tool_calls": [{"name": "time_now", "args": {}}]}
        return {"text": ("I'm TripPilot, your travel planner — ask me to research a place, "
                          "check weather, or plan a trip. Try: 'Plan 3 days in Goa'."),
                "tool_calls": []}

    # -- mock follow-up: synthesize FINAL answer from tool results (loop round 2+)
    def _mock_final(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        last = ""
        for m in reversed(messages):  # last "[round N tool results]" message (not the follow-up user msg)
            if m.get("role") == "assistant" and str(m.get("content", "")).startswith("[round"):
                last = m["content"]
                break
        try:
            start, end = last.find("{"), last.rfind("}")
            blob = last[start:end + 1]
            data = json.loads(blob)
            if isinstance(data, dict) and "result" in data:
                cands = [data]  # single tool-result item (find/rfind strips the outer list)
            else:
                cands = data if isinstance(data, list) else data.get("results", [])
            res = {}
            for it in (cands if isinstance(cands, list) else []):
                r = (it or {}).get("result", {}) if isinstance(it, dict) else {}
                if isinstance(r, dict) and (r.get("brief") or r.get("wikipedia") or r.get("instant_answer")):
                    res = r
                    break
        except Exception:
            res = {}
        if isinstance(res, dict) and (res.get("brief") or res.get("wikipedia") or res.get("instant_answer")):
            parts = []
            if res.get("brief"):
                parts.append(res["brief"])
            for w in (res.get("wikipedia") or [])[:2]:
                parts.append(f"{w.get('title')}: {w.get('summary')} (Source: {w.get('url')})")
            if res.get("instant_answer"):
                ia = res["instant_answer"]
                parts.append(f"{ia.get('text')} (Source: {ia.get('source')} {ia.get('url')})")
            srcs = res.get("sources") or []
            if srcs:
                parts.append("Sources: " + ", ".join(s for s in srcs if s))
            return {"text": " ".join(parts)[:2000], "tool_calls": []}
        # non-web tools: confirm completion
        return {"text": "Done — see the tool result above.", "tool_calls": []}

    async def _real_call(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        import urllib.request
        tool_defs = [{"name": n, "description": m["description"], "args": m["signature"]}
                     for n, m in TOOLS.items()]
        system = ("You are TripPilot, a travel planner assistant. Reply JSON only: "
                  '{"text": str, "tool_calls": [{"name": str, "args": {}}]}. '
                  f"Available tools: {json.dumps(tool_defs)}. Call at most 2 tools per round. "
                  "RULES: (1) Factual questions (what is / who is / tell me about X) MUST call web_lookup "
                  "— never answer from memory alone. "
                  "(2) If tool results already answer the question, set tool_calls=[] and write the final "
                  "answer in text WITH sources. (3) If results are thin, refine: call again with a better "
                  "query. (4) Never invent facts; if lookup finds nothing, say so honestly.")
        prompt = system + "\n\nConversation:\n" + "\n".join(f"{m['role']}: {m['content']}" for m in messages[-6:])
        def post(url: str, headers: Dict[str, str], body: Dict[str, Any]) -> Dict[str, Any]:
            req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", **headers})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode())
        loop = asyncio.get_event_loop()
        usage = {"input": estimate_tokens(prompt), "output": 0}
        model_used = f"{self.provider}/{self.model}"
        if self.provider in _OAI_BASES:
            # OpenAI-compatible APIs (openai, openrouter, cohere-compat, groq, cerebras).
            env_name, auth_name = _OAI_KEY[self.provider]
            key = _load_key(env_name, auth_name)
            if not key:
                raise RuntimeError(f"{self.provider} key missing — set {env_name}")
            headers: Dict[str, str] = {"Authorization": f"Bearer {key}"}
            if self.provider == "openrouter":
                headers.update({"HTTP-Referer": "http://localhost", "X-Title": "pam"})
            body = {"model": self.model, "messages": [{"role": "user", "content": prompt}]}
            out = await loop.run_in_executor(None, lambda: post(
                _OAI_BASES[self.provider] + "/chat/completions", headers, body))
            msg = out["choices"][0]["message"]
            txt = msg.get("content") or ""
            if not txt and msg.get("tool_calls"):  # native tool-calls → flatten
                txt = json.dumps({"text": "", "tool_calls": [
                    {"name": c["function"]["name"], "args": json.loads(c["function"].get("arguments") or "{}")}
                    for c in msg["tool_calls"]]})
            u = out.get("usage", {})
            usage = {"input": u.get("prompt_tokens", usage["input"]), "output": u.get("completion_tokens", 0)}
        elif self.provider == "anthropic":
            body = {"model": self.model,
                    "max_tokens": 800, "messages": [{"role": "user", "content": prompt}]}
            out = await loop.run_in_executor(None, lambda: post(
                "https://api.anthropic.com/v1/messages",
                {"x-api-key": _load_key("ANTHROPIC_API_KEY", ""), "anthropic-version": "2023-06-01"}, body))
            txt = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
        else:  # gemini (default)
            import urllib.parse
            key = _load_key("GEMINI_API_KEY", "")
            if not key:
                raise RuntimeError("GEMINI_API_KEY missing")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(self.model)}:generateContent?key={key}"
            out = await loop.run_in_executor(None, lambda: post(url, {}, {"contents": [{"parts": [{"text": prompt}]}]}))
            txt = out["candidates"][0]["content"]["parts"][0]["text"]
        start, end = txt.find("{"), txt.rfind("}")
        data = json.loads(txt[start:end + 1] if start >= 0 else txt)
        calls = [c for c in data.get("tool_calls", []) if c.get("name") in TOOLS][:2]
        text = str(data.get("text", ""))
        if not usage.get("output"):
            usage["output"] = estimate_tokens(text)
        return {"text": text, "tool_calls": calls, "usage": usage, "model": model_used}

default_llm = LLMClient()

# ------------------------------------------------------------ agent engine
def suggest_followups(user_input: str, tool_names: List[str]) -> List[str]:
    """Next-prompt chips (pam2): 3 contextual follow-ups, rule-based (free, instant)."""
    t = set(tool_names)
    if t & {"web_lookup", "page_reader"}:
        return ["Go deeper on this", "Explain it simply", "Plan a trip here"]
    if t & {"weather", "weather_forecast", "climate_typical"}:
        return ["What should I pack?", "Plan a trip here", "Check another city"]
    return ["Plan 3 days in Goa", "What can you do?", "Check Goa weather"]

_FOLLOWUP_SYSTEM = """You write the follow-up suggestion chips for TripPilot, a travel-planning assistant.
Given the user's last message and TripPilot's answer, propose exactly 3 short prompts the USER
is likely to send next. Rules:
- Specific to THIS conversation: name the actual place / dates / budget / items from the answer.
- Each one moves the trip forward and is something TripPilot can do: tweak the plan (cheaper,
  longer, different area), weather for other dates, packing list, nearby food or sights,
  route between two named places, save + export PDF/calendar, book a hotel/cab (sandbox).
- Don't repeat what the answer already covered in full. No greetings, no questions to TripPilot about itself.
- Max 8 words each, written as the user would type it, in the same language/script the user used
  (Hinglish if they wrote Hinglish).
Return ONLY a JSON array of 3 strings."""


async def smart_followups(llm: Any, user_input: str, answer: str,
                          tool_names: List[str]) -> List[str]:
    """Next-prompt chips from the actual answer (one fast LLM call, 6 s cap);
    rule-based chips if the model is unavailable or returns junk."""
    fallback = suggest_followups(user_input, tool_names)
    if not (answer or "").strip() or getattr(llm, "provider", "mock") == "mock":
        return fallback
    try:
        chat = _fast_chat_model(llm.provider, llm.model)
        msg = await asyncio.wait_for(chat.ainvoke([
            ("system", _FOLLOWUP_SYSTEM),
            ("user", f"User: {(user_input or '')[:600]}\n\nTripPilot's answer:\n{answer[:3500]}\n\n"
                     f"Tools used: {', '.join(sorted(set(tool_names))) or 'none'}"),
        ]), timeout=10)
        txt, _ = _split_thoughts(getattr(msg, "content", msg))
        return parse_followups(txt) or fallback
    except Exception as e:
        print(f"[followups] fallback: {str(e)[:120]}")
        return fallback


def _fast_chat_model(provider: str, model: str):
    """The `fast` role (agent/models.py; default: the same model), without streamed thoughts."""
    provider, model = _models.fast_model((provider, model))
    if provider == "gemini":
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
            return ChatGoogleGenerativeAI(model=model, google_api_key=_load_key("GEMINI_API_KEY", ""),
                                          temperature=0.4)
        except Exception:
            pass
    return build_chat_model(provider, model)


def parse_followups(txt: str) -> List[str]:
    """JSON array (possibly fenced / with chatter) → up to 3 clean, distinct chips."""
    m = re.search(r"\[[\s\S]*\]", txt or "")
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except Exception:
        return []
    out: List[str] = []
    for it in items if isinstance(items, list) else []:
        t = re.sub(r"\[\[|\]\]", "", re.sub(r"\s+", " ", str(it))).strip().strip('"').rstrip(".")
        if 3 <= len(t) <= 70 and t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out[:3]


def sse(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"

class ChatRequest(BaseModel):
    message: str
    thread_id: str = "default_thread"
    provider: Optional[str] = None
    model: Optional[str] = None
    files: List[str] = []  # uploaded image file_ids (vision)

def load_upload_images(file_ids: List[str]) -> List[Dict[str, str]]:
    """Validated uploads → [{name, data_url}] for vision prompts."""
    import base64
    out = []
    for fid in (file_ids or [])[:3]:
        p = UPLOADS_DIR / Path(str(fid)).name
        if p.suffix.lower() not in ALLOWED_EXT or not p.exists():
            continue
        raw = p.read_bytes()[: MAX_UPLOAD_MB * 1024 * 1024]
        mime = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "webp": "webp", "gif": "gif"
                }.get(p.suffix.lower().lstrip("."), "png")
        out.append({"name": p.name,
                    "data_url": f"data:image/{mime};base64," + base64.b64encode(raw).decode()})
    return out

def _unwrap_result(r: Any) -> Any:
    """Normalize a tool trace result to dict-or-str.

    Deep-agents stores the raw ToolMessage object (not a plain dict) in
    tool_traces, and message .content may itself be a list of content
    blocks. Without this unwrap the synth fallback silently drops EVERY
    successful result and tells the user 'no usable results' — even when
    guide + weather data is sitting right there. Never again.
    """
    if r is None:
        return {}
    content = getattr(r, "content", None)
    if content is not None:
        r = content
    if isinstance(r, list):  # content blocks: [{type:text,text:...}, ...]
        texts = []
        for b in r:
            if isinstance(b, str):
                texts.append(b)
            elif isinstance(b, dict) and b.get("text"):
                texts.append(str(b["text"]))
            elif hasattr(b, "text"):
                texts.append(str(b.text))
        r = "\n".join(texts)
    if isinstance(r, str):
        try:
            return json.loads(r)
        except Exception:
            return r
    if isinstance(r, dict):
        return r
    try:
        return json.loads(json.dumps(r, default=str))
    except Exception:
        return str(r)


def _synth_from_tools(user_input: str, tool_traces: List[Dict[str, Any]]) -> str:
    """Last-resort final answer built from tool results (no extra LLM call).
    Used when the agent loop dies (e.g. recursion limit) with findings in hand."""
    weather: List[str] = []
    places: Dict[str, List[str]] = {}
    budget: List[str] = []
    routes: List[str] = []
    intros: List[str] = []
    sources: List[str] = []
    legacy: List[str] = []
    for t in tool_traces:
        name = str(t.get("tool", ""))
        if t.get("error"):
            continue
        r = _unwrap_result(t.get("result"))
        if isinstance(r, str):
            if not r.strip() or r.strip().lower().startswith(("error:", "city not found")):
                continue
            if name == "weather":  # current-conditions string, not forecast dict
                weather.append(f"- Now: {r.strip()[:200]}")
                sources.append("Open-Meteo")
                continue
            r = {"text": r[:600]}
        if not isinstance(r, dict) or r.get("error"):
            continue
        if name == "weather" and r.get("text"):  # wrapped string form
            weather.append(f"- Now: {str(r['text'])[:200]}")
            sources.append("Open-Meteo")
        elif name in ("weather_forecast", "climate_typical", "weather"):
            for d in (r.get("days") or [])[:7]:
                if not isinstance(d, dict):
                    continue
                weather.append(f"- {d.get('date', '?')}: High {d.get('tmax', '?')}°C / "
                               f"Low {d.get('tmin', '?')}°C, {d.get('rain_pct', '?')}% rain")
            if r.get("city"):
                sources.append(f"Open-Meteo ({r['city']})")
        elif name == "destination_guide":
            if r.get("intro"):
                intros.append(f"{r.get('place', '')}: {str(r['intro'])[:500]}")
            if r.get("url"):
                sources.append(str(r["url"]))
        elif name == "nearby_places":
            kind = str(r.get("kind", "places"))
            names = [p.get("name", "?") for p in (r.get("places") or [])[:8]
                     if isinstance(p, dict)]
            if names:
                places.setdefault(kind, []).extend(names)
            sources.append("openstreetmap.org")
        elif name == "budget_calc":
            if r.get("grand_total") is not None:
                budget.append(f"Estimated total ₹{r['grand_total']:,.0f} "
                              f"(budget ₹{r.get('budget', 0):,.0f}, "
                              f"remaining ₹{r.get('remaining', 0):,.0f})")
        elif name == "travel_distance":
            routes.append(f"{r.get('from', '?')} → {r.get('to', '?')}: "
                          f"{r.get('km', '?')} km, ~{r.get('minutes', '?')} min")
        else:  # legacy web shapes
            if r.get("brief"):
                legacy.append(str(r["brief"])[:900])
            for w in (r.get("wikipedia") or [])[:2]:
                if isinstance(w, dict) and w.get("summary"):
                    legacy.append(f"{w.get('title', '')}: {str(w['summary'])[:600]}")
                    if w.get("url"):
                        sources.append(str(w["url"]))
            ia = r.get("instant_answer")
            if isinstance(ia, dict) and ia.get("text"):
                legacy.append(str(ia["text"])[:600])
                if ia.get("url"):
                    sources.append(str(ia["url"]))
    for v in places.values():  # de-dupe, cap
        seen: List[str] = []
        for n in v:
            if n not in seen:
                seen.append(n)
        v[:] = seen[:8]
    out = [f"My full plan ran out of steps, but here's everything I gathered for '{user_input}' (estimated costs):", ""]
    if weather:
        out += ["🌤 Weather", *weather[:7], ""]
    if intros:
        out += ["📍 About", *intros[:2], ""]
    if places:
        out += ["📍 Places found"]
        for kind, names in list(places.items())[:6]:
            out.append(f"- {kind}: " + ", ".join(names))
        out.append("")
    if routes:
        out += ["🛣 Routes", *routes[:6], ""]
    if budget:
        out += ["💰 Budget", *budget[:3], ""]
    if legacy:
        out += legacy[:3] + [""]
    uniq = list(dict.fromkeys(s for s in sources if s))
    if uniq:
        out += ["📚 Sources: " + ", ".join(uniq[:10])]
    body = "\n".join(out).strip()
    found = bool(weather or intros or places or routes or budget or legacy)
    if not found:
        # NEVER-EMPTY GUARANTEE: if any tool actually returned data, show its
        # raw text instead of apologizing. An honest partial answer always beats
        # "no usable results" when findings exist.
        raw_bits = []
        for t in tool_traces:
            if not isinstance(t, dict) or t.get("error"):
                continue
            r = _unwrap_result(t.get("result"))
            if isinstance(r, dict) and not r.get("error"):
                r = " ".join(f"{k}: {v}" for k, v in list(r.items())[:6])[:600]
            r = str(r or "").strip()
            if r and not r.lower().startswith(("error:", "city not found", "{}")):
                raw_bits.append(f"• [{t.get('tool', '?')}] {r[:600]}")
        if raw_bits:
            tried = sorted({str(t.get("tool", "?")) for t in tool_traces if isinstance(t, dict)})
            return (f"My full plan ran out of steps, but here's what I found for '{user_input}':\n\n"
                    + "\n".join(raw_bits[:6])[:3000])
        tried = sorted({str(t.get("tool", "?")) for t in tool_traces if isinstance(t, dict)})
        return ("I couldn't pull together an answer this time — my data "
                f"lookups ({', '.join(tried) or 'no tools'}) gave no usable results. "
                "Please try again in a bit, or rephrase the question.")
    return body[:3000]

_DATE_TAG_RE = re.compile(r"^\[context: today is [^\]]*\]\n")

def _with_date(text: str) -> str:
    """Prefix the real date so "next weekend" resolves to real dates (models guess their training year)."""
    # One line, stripped from history by _DATE_TAG_RE. The style reminder is what makes
    # Flash-Lite actually use the day/[[Place]] format the UI renders.
    facts = [f["text"].replace("]", ")").replace("\n", " ") for f in _memory.store().list()]
    known = f" What I remember about you: {'; '.join(facts)}." if facts else ""
    return (f"[context: today is {datetime.now().strftime('%A, %d %B %Y')}.{known} Reply in the ANSWER STYLE: "
            f"'## Day N — emoji Area: …' + italic vibe line + ☀️/🌤️/🌙 lines, every place name in double square brackets, "
            f"end with one choice question]\n{text}")

def _describe_action(tool: str, args: Dict[str, Any]) -> str:
    a = args or {}
    if tool == "email_itinerary":
        return f"Send the trip itinerary PDF to {a.get('to', '?')}{(' — note: ' + str(a.get('note', ''))[:80]) if a.get('note') else ''}?"
    if tool == "gmail_send":
        return f"Send an email to {a.get('to', '?')} — subject: “{(a.get('subject', '') or '')[:80]}”?"
    if tool == "set_reminder":
        return f"Set a reminder for {a.get('when', '?')}: “{(a.get('message', '') or '')[:100]}”?"
    if tool == "book_hotel":
        return (f"SIMULATED booking: hotel in {a.get('area', '?')} from {a.get('check_in', '?')} "
                f"for {a.get('nights', '?')} night(s), {a.get('guests', '?')} guests"
                f"{(' (max ' + str(a.get('max_price', '')) + ')') if a.get('max_price') else ''}? No payment will be made.")
    if tool == "book_cab":
        return (f"SIMULATED booking: cab {a.get('from_place', '?')} → {a.get('to_place', '?')} "
                f"at {a.get('datetime', '?')}? No payment will be made.")
    return f"Run {tool} with {str(args)[:200]}?"

async def _pending_interrupts(agent, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read paused interrupts after a run: [{id, tool, args, description}]."""
    try:
        state = await agent.aget_state(config)
    except Exception as e:
        print(f"[deep] aget_state: {e}")
        return []
    out = []
    for i, iv in enumerate(getattr(state, "interrupts", None) or []):
        try:
            val = iv.value if hasattr(iv, "value") else iv
            ask = _ask.parse_interrupt_value(val)
            if ask:
                out.append({"id": getattr(iv, "id", None) or f"int_{i}", "kind": "ask", **ask})
                continue
            plan = _plan.parse_interrupt_value(val)
            if plan:
                out.append({"id": getattr(iv, "id", None) or f"int_{i}", "kind": "plan", **plan})
                continue
            reqs = (val.get("action_requests", []) if isinstance(val, dict) else [])
            for r in reqs:
                desc = r.get("description", "") or ""
                out.append({"id": getattr(iv, "id", None) or f"int_{i}",
                            "tool": r.get("name", "?"), "args": r.get("args", {}) or {},
                            "description": desc})
            if out:
                # fill plain-English descriptions
                for o in out[-len(reqs):]:
                    o["description"] = _describe_action(o["tool"], o["args"])
        except Exception as e:
            print(f"[deep] interrupt parse: {e}")
    return out

async def _hook_interrupts(thread_id: str, interrupts: List[Dict[str, Any]]) -> None:
    """PermissionRequest for each approval, Notification when the user has to act (observe only)."""
    for iv in interrupts:
        if iv.get("kind") not in ("ask", "plan"):
            await asyncio.to_thread(_hooks.run, "PermissionRequest",
                                    {"session_id": thread_id, "tool_name": iv.get("tool"),
                                     "tool_input": iv.get("args"), "description": iv.get("description")},
                                    iv.get("tool", ""))
    what = {"ask": "TripPilot has a question for you", "plan": "A plan is ready for your approval"}
    msg = what.get(interrupts[0].get("kind", ""), "TripPilot needs your approval") if interrupts else ""
    if msg:
        await asyncio.to_thread(_hooks.run, "Notification", {"session_id": thread_id, "message": msg})


def _interrupt_frames(interrupts: List[Dict[str, Any]], trace_id: str) -> tuple:
    """SSE frames for paused interrupts + the done status they end the run with."""
    frames, asking, planning = [], False, False
    for iv in interrupts:
        if iv.get("kind") == "ask":
            asking = True
            frames.append(sse({"type": "ask_user", "interrupt_id": iv["id"], "question": iv["question"],
                               "options": iv["options"], "trace_id": trace_id}))
        elif iv.get("kind") == "plan":
            planning = True
            frames.append(sse({"type": "plan_approval", "interrupt_id": iv["id"], "plan": iv["plan"],
                               "trace_id": trace_id}))
        else:
            frames.append(sse({"type": "approval_required", "interrupt_id": iv["id"],
                               "tool": iv["tool"], "args": iv["args"],
                               "description": iv["description"], "trace_id": trace_id}))
    status = "awaiting_plan" if planning else "awaiting_input" if asking else "awaiting_approval"
    return frames, status


async def pending_question(thread_id: str, llm: Any) -> Optional[Dict[str, Any]]:
    """The ask_user interrupt this chat is waiting on, if any."""
    if llm.provider == "mock" or not _DEEP_OK:
        return None
    try:
        agent = await _agent_for(thread_id, llm.provider, llm.model)
        ivs = await _pending_interrupts(agent, {"configurable": {"thread_id": _cp_thread(thread_id)}})
    except Exception as e:
        print(f"[ask] pending check failed: {e}")
        return None
    return next((iv for iv in ivs if iv.get("kind") == "ask"), None)


def _lf_url(trace_id: Optional[str]) -> Optional[str]:
    try:
        if _langfuse is not None and trace_id:
            return _langfuse.get_trace_url(trace_id=str(trace_id))
    except Exception:
        pass
    return None

def _split_thoughts(content: Any) -> tuple:
    """Split stream chunks into (visible_text, reasoning_text)."""
    if isinstance(content, str):
        return content, ""
    if isinstance(content, list):
        text, thought = [], []
        for p in content:
            if not isinstance(p, dict):
                continue
            t = p.get("text", "") or ""
            if not t:
                continue
            if p.get("thought") is True or p.get("type") == "reasoning_content":
                thought.append(t)
            else:
                text.append(t)
        return "".join(text), "".join(thought)
    return "", ""

def _budget_sources(srcs: Any, shown: set) -> list:
    """Run-total source cap (MAX_RUN_SOURCES unique urls per run). The agent
    keeps full results internally — only the UI chips are budgeted."""
    fresh = [s for s in (srcs or [])
             if isinstance(s, dict) and s.get("url") and s["url"] not in shown]
    take = fresh[: max(0, MAX_RUN_SOURCES - len(shown))]
    for s in take:
        shown.add(s["url"])
    return take


def _extract_sources(tool: str, args: Any, result: Any) -> List[Dict[str, str]]:
    """[{title,url}] for research tools — powers the UI source chips."""
    # weather (current conditions) is a plain string, not JSON — chip it first.
    if tool == "weather" and isinstance(result, str) \
            and result.strip() and not result.strip().lower().startswith(("error:", "city not found")):
        return [{"title": "Open-Meteo", "url": "https://open-meteo.com/"}]
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except Exception:
            return []
    if not isinstance(result, dict):
        return []
    out, seen = [], set()

    def add(title, url):
        title, url = str(title or "").strip()[:120], str(url or "").strip()
        if title and url.startswith("http") and url not in seen:
            seen.add(url)
            out.append({"title": title, "url": url})

    for w in (result.get("wikipedia") or [])[:4]:
        if isinstance(w, dict):
            add(w.get("title"), w.get("url"))
    for w in (result.get("web") or [])[:6]:
        if isinstance(w, dict):
            add(w.get("title"), w.get("url"))
    ia = result.get("instant_answer")
    if isinstance(ia, dict):
        add(ia.get("source") or "Answer", ia.get("url"))
    for u in (result.get("sources") or [])[:6]:
        add(u.split("/wiki/")[-1].replace("_", " ") if "/wiki/" in u else u, u)
    # destination_guide returns a single url (Wikivoyage) — not wikipedia/web keys
    if result.get("url") and tool == "destination_guide":
        add(result.get("place") or "Travel guide", result["url"])
    # nearby_places returns per-place map urls + an OSM source marker
    if tool == "nearby_places":
        for p in (result.get("places") or [])[:6]:
            if isinstance(p, dict):
                add(p.get("name"), p.get("url"))
        if result.get("places"):
            add("OpenStreetMap", "https://www.openstreetmap.org/")
    # weather tools carry city + open-meteo source marker, no URL at all
    if tool in ("weather_forecast", "climate_typical") and result.get("city"):
        add(f"Open-Meteo ({result['city']})", "https://open-meteo.com/")
    if tool == "travel_distance" and result.get("km") is not None:
        add("OSRM routing", "https://router.project-osrm.org/")
    return out[:8]

def _extract_artifact(tool: str, result: Any) -> Optional[Dict[str, str]]:
    if tool not in ("export_itinerary", "create_calendar_file"):
        return None
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except Exception:
            return None
    if not isinstance(result, dict) or result.get("error"):
        return None
    fmt = str(result.get("format", "")).lower()
    kind = {"pdf": "pdf", "md": "md", "ics": "ics"}.get(fmt)
    if not kind or not result.get("url"):
        return None
    return {"kind": kind, "url": result["url"], "name": result.get("name", "")}

def _extract_trip(tool: str, result: Any) -> Optional[Dict[str, str]]:
    if tool not in ("save_trip", "update_trip"):
        return None
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except Exception:
            return None
    if not isinstance(result, dict) or not result.get("trip_id"):
        return None
    return {"trip_id": result["trip_id"], "title": result.get("title", "")}

def _extract_todos(tool_input: Any) -> Optional[List[Dict[str, str]]]:
    """TodoListMiddleware calls write_todos — surface the live plan."""
    if not isinstance(tool_input, dict):
        return None
    todos = tool_input.get("todos")
    if not isinstance(todos, list):
        return None
    out = []
    for t in todos[:12]:
        if isinstance(t, dict) and t.get("content"):
            out.append({"content": str(t["content"])[:160],
                        "status": str(t.get("status", "pending"))})
    return out or None

async def _bounded_events(stream, budget: "_budgets.RunBudget"):
    """Yield agent events until the run's wall-clock budget runs out."""
    it = stream.__aiter__()
    while True:
        rem = budget.remaining_seconds()
        try:
            ev = await (asyncio.wait_for(it.__anext__(), timeout=rem) if rem else it.__anext__())
        except StopAsyncIteration:
            return
        except asyncio.TimeoutError:
            budget.stop("time")
            try:
                await it.aclose()
            except Exception:
                pass
            return
        yield ev


def _budget_event(budget: "_budgets.RunBudget", ev: Dict[str, Any],
                  loops: Optional["_rel.LoopGuard"] = None) -> bool:
    """Count model usage and watch for loops from one agent event; True when the run
    must stop (any limit other than the normal tool cap, or a loop)."""
    kind, name = ev.get("event"), ev.get("name", "")
    data = ev.get("data") or {}
    if kind == "on_chat_model_end":
        out = data.get("output")
        budget.add_usage(getattr(out, "usage_metadata", None))
        bad = len(getattr(out, "invalid_tool_calls", None) or [])
        if loops is not None and bad and loops.malformed(bad):
            budget.stop("malformed")
    elif loops is not None and name not in ("write_todos", _ask.ASK_TOOL):
        stuck = False
        if kind == "on_tool_start":
            stuck = loops.call(name, data.get("input"))
        elif kind == "on_tool_end":
            out = data.get("output")
            stuck = loops.result(_rel.succeeded(getattr(out, "content", out)))
        elif kind == "on_tool_error":
            stuck = loops.result(False)
            if _rel.is_malformed(data.get("error")) and loops.malformed():
                budget.stop("malformed")
        if stuck:
            budget.stop("loop")
    return budget.check() not in (None, "tool_calls")


async def run_deep_resumed(agent, llm, thread_id: str, cmds: List[Dict[str, Any]],
                           resume: Any = None):
    """Continue a paused run after human decisions (same SSE contract).
    resume overrides the Command payload (ask_user answers: {"answer": ...})."""
    from langgraph.types import Command
    trace_id = uuid.uuid4().hex[:12]
    t_start = time.time()
    tool_traces: List[Dict[str, Any]] = []
    shown_urls: set = set()  # run-total source budget (MAX_RUN_SOURCES)
    lf = lf_trace("trip_planner", thread_id, input=f"[resume x{len(cmds)}]",
                  metadata={"local_trace_id": trace_id, "resumed": True})
    agent_span = lf_span(lf, "TripPilot", input=f"[resume x{len(cmds)}]")
    handler = lf_langchain_handler()
    yield sse({"type": "agent_start", "agent": "TripPilot (resumed)",
               "trace_id": trace_id, "thread_id": thread_id,
               "llm_provider": llm.provider, "llm_model": llm.model,
               "engine": "deepagents", "resumed": True,
               "langfuse": handler is not None})
    config: Dict[str, Any] = {"recursion_limit": 35, "run_name": "trip_planner",
                              "configurable": {"thread_id": _cp_thread(thread_id)},
                              "metadata": {"thread_id": thread_id, "resumed": True,
                                           "langfuse_session_id": thread_id,
                                           "langfuse_user_id": "demo-user",
                                           "langfuse_trace_name": "TripPilot (resumed)",
                                           "prompt_versions": dict(_PROMPT_VERSIONS)},
                              "tags": ["trippilot", llm.provider]}
    if handler is not None:
        config["callbacks"] = [handler]
    budget = _budgets.RunBudget(provider=llm.provider, model=llm.model, max_tool_calls=MAX_AGENT_TOOLS)
    loops = _rel.LoopGuard()
    _rel.current_thread.set(thread_id)
    start_ts: Dict[str, float] = {}
    sub_runs: set = set()
    root_lf_id: Optional[str] = None
    final_text, streamed_any = "", False
    try:
        async for ev in _bounded_events(agent.astream_events(Command(resume=resume if resume is not None else {"decisions": cmds}),
                                                             config=config, version="v2"), budget):
            if _budget_event(budget, ev, loops):
                break
            for said in _mw.STEER.delivered(thread_id):  # sent mid-run, now in the conversation
                yield _notice("steer", f"Added to this answer: “{said[:200]}”")
            kind, name = ev.get("event", ""), ev.get("name", "")
            parents = set(ev.get("parent_ids") or [])
            # Framework trace root = the trip_planner chain start. Name match
            # first (a parentless nested middleware start would point the
            # "View trace" URL at the wrong trace → empty graph in Langfuse).
            if kind == "on_chain_start" and root_lf_id is None and (
                    name == "trip_planner" or not parents):
                root_lf_id = str(ev.get("run_id"))
            in_subagent = bool(parents & sub_runs)
            data = ev.get("data", {}) or {}
            evid, eparent = ev.get("run_id", ""), (ev.get("parent_ids") or [None])[0]
            if kind == "on_chat_model_stream" and not in_subagent:
                txt, thought = _split_thoughts(getattr(data.get("chunk"), "content", None))
                if thought:
                    yield sse({"type": "thinking_delta", "id": evid, "parent_id": eparent,
                               "content": thought, "trace_id": trace_id})
                if txt:
                    streamed_any = True
                    final_text += txt
                    yield sse({"type": "text_delta", "content": txt, "trace_id": trace_id})
            elif kind == "on_chat_model_end" and not in_subagent:
                c, _ = _split_thoughts(getattr(data.get("output"), "content", None))
                if c.strip():
                    final_text = c
            elif kind == "on_tool_start":
                start_ts[ev.get("run_id", "")] = time.time()
                inp = data.get("input")
                if name == "task" and isinstance(inp, dict):
                    sub_runs.add(ev.get("run_id", ""))
                    sub = str(inp.get("subagent_type", "researcher"))
                    asyncio.create_task(asyncio.to_thread(
                        _hooks.run, "SubagentStart", {"session_id": thread_id, "agent_type": sub}))
                    yield sse({"type": "subagent_start", "id": evid, "parent_id": eparent,
                               "agent": sub,
                               "parent": "TripPilot",
                               "sub_id": f"sub_{ev.get('run_id', '')[:6]}",
                               "task": inp.get("task", inp.get("description", ""))})
                args = inp if isinstance(inp, dict) else {"input": str(inp)[:500]}
                yield sse({"type": "tool_call_start", "id": evid, "parent_id": eparent,
                           "tool": name, "args": args, "started_at": _now_iso(),
                           "trace_id": trace_id})
                todos = _extract_todos(args) if name == "write_todos" else None
                if todos:
                    yield sse({"type": "todo_update", "id": evid, "todos": todos,
                               "trace_id": trace_id})
            elif kind in ("on_tool_end", "on_tool_error"):
                t0 = start_ts.pop(ev.get("run_id", ""), t_start)
                latency = (time.time() - t0) * 1000
                if kind == "on_tool_error":
                    err = str(data.get("error", "tool error"))[:300]
                    tool_traces.append({"tool": name, "args": {}, "result": None,
                                        "latency_ms": round(latency, 1), "error": err})
                    yield sse({"type": "tool_call_error", "id": evid, "parent_id": eparent,
                               "tool": name, "error": err, "trace_id": trace_id})
                else:
                    res = data.get("output")
                    tool_traces.append({"tool": name, "args": {}, "result": res,
                                        "latency_ms": round(latency, 1), "error": None})
                    r = res.content if hasattr(res, "content") else res
                    end_ev: Dict[str, Any] = {"type": "tool_call_end", "id": evid,
                                              "parent_id": eparent, "tool": name,
                                              "result": (r if isinstance(r, (dict, list)) else str(r)[:2000]),
                                              "latency_ms": round(latency, 1), "trace_id": trace_id}
                    srcs = _budget_sources(_extract_sources(name, {}, r), shown_urls)
                    if srcs:
                        end_ev["sources"] = srcs
                    art = _extract_artifact(name, r)
                    if art:
                        end_ev["artifact"] = art
                        yield sse({"type": "artifact", **art, "trace_id": trace_id})
                    trip = _extract_trip(name, r)
                    if trip:
                        end_ev["trip"] = trip
                        try:
                            from tools import db as _db2
                            _db2.link_thread_trip(thread_id, trip.get("trip_id", ""))
                        except Exception:
                            pass
                        yield sse({"type": "trip_update", **trip, "trace_id": trace_id})
                    yield sse(end_ev)
                if name == "task":
                    asyncio.create_task(asyncio.to_thread(
                        _hooks.run, "SubagentStop", {"session_id": thread_id}))
                    yield sse({"type": "subagent_end", "id": evid, "parent_id": eparent,
                               "agent": "Sub-agent", "trace_id": trace_id})
                if name not in ("write_todos", _ask.ASK_TOOL):
                    budget.add_tool_call()
                    if budget.check():
                        break
    except Exception as e:
        print(f"[deep] resumed run failed: {e}")
        final_text = final_text or f"Resume failed: {e}"[:200]
    if budget.notice():
        yield sse({"type": "notice", "kind": "budget", "limit": budget.stopped,
                   "message": budget.notice(), "trace_id": trace_id})
    try:  # framework trace id from the handler (see run_deep note)
        hid = getattr(handler, "last_trace_id", None)
        if hid:
            root_lf_id = str(hid)
    except Exception:
        pass
    interrupts = await _pending_interrupts(agent, config)
    if interrupts:  # e.g. answered a question, now a booking needs approval
        if final_text.strip() and not streamed_any:
            yield sse({"type": "text_delta", "content": final_text.strip(), "trace_id": trace_id})
        frames, status = _interrupt_frames(interrupts, trace_id)
        asyncio.create_task(_hook_interrupts(thread_id, interrupts))
        for f in frames:
            yield f
        _budgets.record_thread(thread_id, budget.tokens, budget.cost_usd)
        lf_end(agent_span, output=f"[{status}]")
        yield sse({"type": "done", "trace_id": trace_id,
                   "latency_ms": round((time.time() - t_start) * 1000, 1),
                   "status": status, "usage": budget.usage()})
        return
    if not final_text.strip() and tool_traces:
        # Same cap-hit rescue as run_deep: the resumed run spent its tool budget
        # (e.g. researching after an ask_user answer) before writing an answer.
        asks = [m["content"] for m in _thread_msgs.get(thread_id, []) if m.get("role") == "user"][-2:]
        composed = await _compose_from_findings(llm, " / ".join(asks), tool_traces)
        final_text = composed or _synth_from_tools(" / ".join(asks), tool_traces) or ""
    text = final_text.strip()
    if text:
        thread_remember(thread_id, "assistant", f"[after approval] {text[:2000]}")
    if text and not streamed_any:
        for i in range(0, len(text), 60):
            yield sse({"type": "text_delta", "content": text[i:i + 60], "trace_id": trace_id})
            await asyncio.sleep(0.01)
    total_ms = (time.time() - t_start) * 1000
    ok = all(not t["error"] for t in tool_traces)
    trace = {"trace_id": trace_id, "thread_id": thread_id, "at": _now_iso(),
             "agent": "TripPilot (resumed)", "engine": "deepagents",
             "llm_provider": llm.provider, "llm_model": f"{llm.provider}/{llm.model}",
             "input": "[resume]", "output": text, "tools": tool_traces,
             "latency_ms": round(total_ms, 1),
             "input_tokens": budget.input_tokens, "output_tokens": budget.output_tokens or estimate_tokens(text),
             "usage": budget.usage(),
             "eval": {"tool_success": ok, "tool_count": len(tool_traces), "scores": {}}}
    trace["eval"]["scores"] = run_eval_scorers(trace)
    save_trace(trace)
    log_run(trace)
    lf_end(agent_span, output=text)
    if lf is not None:
        try:
            lf.score(name="tool_success", value=1 if ok else 0, trace_id=root_lf_id)
            lf.score_all(trace["eval"]["scores"], trace_id=root_lf_id)
            _langfuse.flush()  # type: ignore[union-attr]
            # The langchain handler batches on its OWN client — flush it too,
            # or spans die in the buffer on the next backend restart.
            hc = getattr(handler, "_langfuse_client", None)
            if hc is not None and hasattr(hc, "flush"):
                hc.flush()
        except Exception as e:
            print(f"[lf-err] score: {e}")
    last_q = next((m["content"] for m in reversed(_thread_msgs.get(thread_id, []))
                   if m.get("role") == "user"), "")
    _budgets.record_thread(thread_id, budget.tokens, budget.cost_usd)
    yield sse({"type": "done", "trace_id": trace_id, "latency_ms": round(total_ms, 1),
               "status": "complete", "usage": budget.usage()})
    # Chips come after done: the answer is final and the UI is free while they're written.
    yield sse({"type": "suggestions",
               "items": await smart_followups(llm, last_q, text, [t["tool"] for t in tool_traces]),
               "trace_id": trace_id})

def _compose_system() -> str:
    # Same answer style as the agent: most plans finish through this composer
    # (the 4-tool cap is hit on purpose for speed), so it must speak the UI's format.
    from agent.prompts import ANSWER_STYLE
    return (
        "You are TripPilot writing the FINAL answer from research findings already "
        "gathered. No more tool calls — write now. Answer the user's ACTUAL question "
        "using the findings below (plus general travel knowledge for transport tips like "
        "local trains/metro/auto). NEVER invent specific places, hotels, restaurants, prices "
        "or URLs — only use what's in the findings; label every cost 'estimated'. IGNORE "
        "findings irrelevant to the question. Clean any wiki-markup into plain readable text.\n\n"
        + ANSWER_STYLE
    )


async def _compose_from_findings(llm: Any, user_input: str,
                                tool_traces: List[Dict[str, Any]]) -> str:
    """Cap-hit rescue: ONE direct LLM call (no tools) turns findings into the
    composed answer the agent ran out of budget to write. This restores the old
    answer quality — the raw-findings dump in _synth_from_tools is only the
    last resort if this call fails."""
    bits = []
    for t in tool_traces:
        if not isinstance(t, dict) or t.get("error"):
            continue
        r = _unwrap_result(t.get("result"))
        if isinstance(r, dict):
            if r.get("error"):
                continue
            r = json.dumps(r, default=str)[:1500]
        r = str(r or "").strip()
        if r and not r.lower().startswith(("error:", "city not found")):
            bits.append(f"[{t.get('tool', '?')}] {r[:1500]}")
    if not bits:
        return ""
    try:
        chat = build_chat_model(llm.provider, llm.model)
        msg = await asyncio.wait_for(chat.ainvoke([
            ("system", _compose_system()),
            ("user", f"Question: {user_input}\n\nFindings:\n" + "\n\n".join(bits[:8])),
        ]), timeout=60)
        txt, _ = _split_thoughts(getattr(msg, "content", msg))
        return (txt or "").strip()[:4000]
    except Exception as e:
        print(f"[deep] compose pass failed: {e}")
        return ""


async def run_deep(agent, llm, user_input: str, thread_id: str, files: Optional[List[str]] = None,
                   continuing: bool = False, stop_hook_active: bool = False):
    """Deep Agents run → SAME SSE contract as legacy (agent/tool/subagent/text/done)."""
    trace_id = uuid.uuid4().hex[:12]
    t_start = time.time()
    tool_traces: List[Dict[str, Any]] = []
    shown_urls: set = set()  # run-total source budget (MAX_RUN_SOURCES)
    lf = lf_trace("bloo_agent_execution", thread_id, input=user_input,
                  metadata={"local_trace_id": trace_id, "provider": llm.provider,
                            "model": llm.model, "engine": "deepagents"})
    agent_span = lf_span(lf, "TripPilot", input=user_input)
    handler = lf_langchain_handler()
    yield sse({"type": "agent_start", "agent": "TripPilot",
               "trace_id": trace_id, "thread_id": thread_id,
               "llm_provider": llm.provider, "llm_model": llm.model,
               "engine": "deepagents", "langfuse": handler is not None,
               **({"resumed": True} if continuing else {})})  # continuing: same turn, keep timeline
    config: Dict[str, Any] = {"recursion_limit": 35, "run_name": "trip_planner",
                              "configurable": {"thread_id": _cp_thread(thread_id)},
                              "metadata": {"thread_id": thread_id, "provider": llm.provider,
                                           "model": llm.model,
                                           "langfuse_session_id": thread_id,
                                           "langfuse_user_id": "demo-user",
                                           "langfuse_trace_name": f"TripPilot: {(user_input or '')[:60]}",
                                           "prompt_versions": dict(_PROMPT_VERSIONS)},
                              "tags": ["trippilot", llm.provider]}
    if handler is not None:
        config["callbacks"] = [handler]
    budget = _budgets.RunBudget(provider=llm.provider, model=llm.model, max_tool_calls=MAX_AGENT_TOOLS)
    loops = _rel.LoopGuard()
    _rel.current_thread.set(thread_id)
    start_ts: Dict[str, float] = {}
    sub_runs: set = set()  # task-tool run_ids → their subtree = sub-agent text (skip for main answer)
    root_lf_id: Optional[str] = None  # framework trace id → scores land on the viewed trace
    final_text, streamed_any = "", False
    history: List[Any] = [(m["role"], m["content"])
                          for m in thread_history_msgs(thread_id)[-MAX_HISTORY:]]
    # The checkpointer already holds this thread's messages; re-sending history
    # would append every past turn again (duplicated history, growing prompts).
    try:
        saved = await agent.aget_state(config)
        if (getattr(saved, "values", None) or {}).get("messages"):
            history = []
        elif _cp_thread(thread_id) != thread_id:
            # Compacted chat: summary + the last exchange. Cleared chat (no summary): nothing.
            summary = _thread_summary(thread_id)
            history = [("user", f"[Summary of our earlier conversation]\n{summary}"),
                       ("assistant", "Thanks, I have the context."), *history[-2:]] if summary else []
    except Exception as e:
        print(f"[deep] aget_state (history dedupe): {e}")
    imgs = load_upload_images(files or [])
    if imgs and not _models.capabilities(llm.provider, llm.model).get("vision"):
        yield sse({"type": "notice", "kind": "model", "trace_id": trace_id,
                   "message": f"{llm.model} can't see images, so I left your photos out. "
                              "Pick a vision model (e.g. Gemini) to use them."})
        imgs = []
    if imgs:
        from langchain_core.messages import HumanMessage
        blocks: List[Dict[str, Any]] = [{"type": "text", "text": _with_date(user_input or "Describe this image.")}]
        blocks += [{"type": "image_url", "image_url": {"url": im["data_url"]}} for im in imgs]
        input_msgs: List[Any] = history + [HumanMessage(content=blocks)]
    else:
        input_msgs = history + [("user", _with_date(user_input))]
    try:
        async for ev in _bounded_events(agent.astream_events({"messages": input_msgs},
                                                             config=config, version="v2"), budget):
            if _budget_event(budget, ev, loops):
                break
            for said in _mw.STEER.delivered(thread_id):  # sent mid-run, now in the conversation
                yield _notice("steer", f"Added to this answer: “{said[:200]}”")
            kind, name = ev.get("event", ""), ev.get("name", "")
            parents = set(ev.get("parent_ids") or [])
            # Framework trace root = the trip_planner chain start. Name match
            # first (a parentless nested middleware start would point the
            # "View trace" URL at the wrong trace → empty graph in Langfuse).
            if kind == "on_chain_start" and root_lf_id is None and (
                    name == "trip_planner" or not parents):
                root_lf_id = str(ev.get("run_id"))
            in_subagent = bool(parents & sub_runs)
            data = ev.get("data", {}) or {}
            evid, eparent = ev.get("run_id", ""), (ev.get("parent_ids") or [None])[0]
            if kind == "on_chat_model_stream" and not in_subagent:
                txt, thought = _split_thoughts(getattr(data.get("chunk"), "content", None))
                if thought:
                    yield sse({"type": "thinking_delta", "id": evid, "parent_id": eparent,
                               "content": thought, "trace_id": trace_id})
                if txt:
                    streamed_any = True
                    final_text += txt
                    yield sse({"type": "text_delta", "content": txt, "trace_id": trace_id})
            elif kind == "on_chat_model_end" and not in_subagent:
                c, _ = _split_thoughts(getattr(data.get("output"), "content", None))
                if c.strip():
                    final_text = c
            elif kind == "on_tool_start":
                start_ts[ev.get("run_id", "")] = time.time()
                inp = data.get("input")
                if name == "task" and isinstance(inp, dict):
                    sub_runs.add(ev.get("run_id", ""))
                    sub = str(inp.get("subagent_type", "researcher"))
                    asyncio.create_task(asyncio.to_thread(
                        _hooks.run, "SubagentStart", {"session_id": thread_id, "agent_type": sub}))
                    yield sse({"type": "subagent_start", "id": evid, "parent_id": eparent,
                               "agent": sub,
                               "parent": "TripPilot",
                               "sub_id": f"sub_{ev.get('run_id', '')[:6]}",
                               "task": inp.get("task", inp.get("description", ""))})
                args = inp if isinstance(inp, dict) else {"input": str(inp)[:500]}
                yield sse({"type": "tool_call_start", "id": evid, "parent_id": eparent,
                           "tool": name, "args": args, "started_at": _now_iso(),
                           "trace_id": trace_id})
                todos = _extract_todos(args) if name == "write_todos" else None
                if todos:
                    yield sse({"type": "todo_update", "id": evid, "todos": todos,
                               "trace_id": trace_id})
            elif kind in ("on_tool_end", "on_tool_error"):
                t0 = start_ts.pop(ev.get("run_id", ""), t_start)
                latency = (time.time() - t0) * 1000
                if kind == "on_tool_error":
                    err = str(data.get("error", "tool error"))[:300]
                    tool_traces.append({"tool": name, "args": {}, "result": None,
                                        "latency_ms": round(latency, 1), "error": err})
                    yield sse({"type": "tool_call_error", "id": evid, "parent_id": eparent,
                               "tool": name, "error": err, "trace_id": trace_id})
                else:
                    res = data.get("output")
                    tool_traces.append({"tool": name, "args": {}, "result": res,
                                        "latency_ms": round(latency, 1), "error": None})
                    r = res.content if hasattr(res, "content") else res
                    end_ev: Dict[str, Any] = {"type": "tool_call_end", "id": evid,
                                              "parent_id": eparent, "tool": name,
                                              "result": (r if isinstance(r, (dict, list)) else str(r)[:2000]),
                                              "latency_ms": round(latency, 1), "trace_id": trace_id}
                    srcs = _budget_sources(_extract_sources(name, {}, r), shown_urls)
                    if srcs:
                        end_ev["sources"] = srcs
                    art = _extract_artifact(name, r)
                    if art:
                        end_ev["artifact"] = art
                        yield sse({"type": "artifact", **art, "trace_id": trace_id})
                    trip = _extract_trip(name, r)
                    if trip:
                        end_ev["trip"] = trip
                        try:
                            from tools import db as _db2
                            _db2.link_thread_trip(thread_id, trip.get("trip_id", ""))
                        except Exception:
                            pass
                        yield sse({"type": "trip_update", **trip, "trace_id": trace_id})
                    yield sse(end_ev)
                if name == "task":
                    asyncio.create_task(asyncio.to_thread(
                        _hooks.run, "SubagentStop", {"session_id": thread_id}))
                    yield sse({"type": "subagent_end", "id": evid, "parent_id": eparent,
                               "agent": "Sub-agent", "trace_id": trace_id})
                # HARD CAP: max 4 tool executions per run (user budget). Stop
                # feeding the agent; finalize from findings gathered so far.
                if name not in ("write_todos", _ask.ASK_TOOL):
                    budget.add_tool_call()
                    if budget.check():
                        break
    except Exception as e:
        print(f"[deep] run failed: {e}")
        llm._provider_error = e
        synth = _synth_from_tools(user_input, tool_traces)
        err_text = ""
        if _rel.is_overflow(e) and not tool_traces and not streamed_any:
            llm._context_overflow = True  # dispatcher compacts the chat and retries once
            final_text = ""
        elif synth and tool_traces and not streamed_any:
            # Findings in hand → clean answer, streamed below. (Without findings the synth
            # is only an apology, which used to hide provider failures from the retry path.)
            final_text = synth
        elif any(h in str(e) for h in _PROVIDER_ERR_HINTS) and not tool_traces and not streamed_any:
            llm._provider_failed = True  # dispatcher retries once on the fallback model
            final_text = ""
        else:
            if not streamed_any:
                err_text = (f"Provider hiccup ({llm.provider}/{llm.model}): {str(e)[:150]}. "
                            "Try another model from the dropdown.")
                yield sse({"type": "text_delta", "content": err_text, "trace_id": trace_id})
                streamed_any = True
            final_text = final_text or err_text
    if budget.notice():
        yield sse({"type": "notice", "kind": "budget", "limit": budget.stopped,
                   "message": budget.notice(), "trace_id": trace_id})
    if getattr(llm, "_provider_failed", False) or getattr(llm, "_context_overflow", False):
        # Nothing was produced; the dispatcher retries / compacts. End quietly:
        # no fallback text, no done, nothing remembered twice.
        lf_end(agent_span, output=f"handed back to dispatcher: {str(getattr(llm, '_provider_error', ''))[:200]}")
        return
    # Framework trace id straight from the handler. (The old approach sniffed
    # on_chain_start events, but langchain 1.x no longer surfaces them in
    # astream_events — hence missing "View trace" links / wrong traces.)
    try:
        hid = getattr(handler, "last_trace_id", None)
        if hid:
            root_lf_id = str(hid)
    except Exception:
        pass
    if not final_text.strip() and tool_traces:
        composed = await _compose_from_findings(llm, user_input, tool_traces)
        if composed:
            final_text = composed  # cap-hit rescue: real composed answer, streamed below
        else:
            synth = _synth_from_tools(user_input, tool_traces)
            if synth:
                final_text = synth  # last resort: raw findings dump
    # ---- human-in-the-loop: surface pending approvals, end as awaiting_approval
    interrupts = await _pending_interrupts(agent, config)
    if interrupts:
        # Persist the chat before pausing, so it keeps its real title (not "[resume]")
        # and survives a restart while waiting on the user.
        thread_remember(thread_id, "user", user_input)
        try:
            from tools import db as _db
            _db.upsert_thread(thread_id, thread_title_for(user_input))
        except Exception:
            pass
        frames, status = _interrupt_frames(interrupts, trace_id)
        asyncio.create_task(_hook_interrupts(thread_id, interrupts))
        for f in frames:
            yield f
        _budgets.record_thread(thread_id, budget.tokens, budget.cost_usd)
        lf_end(agent_span, output=f"[{status}]")
        yield sse({"type": "done", "trace_id": trace_id,
                   "latency_ms": round((time.time() - t_start) * 1000, 1),
                   "status": status, "usage": budget.usage()})
        return
    text = final_text.strip()
    if not text:
        # Never end silent: timeline shows tools ran, so always say something.
        text = ("I couldn't pull together an answer this time — my data "
                "lookups failed. Please try again in a bit.")
    img_tag = "".join(f" [image: {im['name']}]" for im in imgs) if imgs else ""
    thread_remember(thread_id, "user", user_input + img_tag)
    if text:
        thread_remember(thread_id, "assistant", text)
    try:
        from tools import db as _db
        _db.upsert_thread(thread_id, thread_title_for(user_input))
    except Exception:
        pass
    # Plan mode: whatever plan the run ended with (model text or the cap-hit compose)
    # goes up for approval, even if the model never reached exit_plan_mode.
    plan_pending = bool(final_text.strip()) and _thread_mode(thread_id) == "plan"
    if text and not streamed_any and not plan_pending:
        for i in range(0, len(text), 60):
            yield sse({"type": "text_delta", "content": text[i:i + 60], "trace_id": trace_id})
            await asyncio.sleep(0.01)
    if plan_pending:
        try:
            from tools import db as _db
            _db.set_pending_plan(thread_id, text)
        except Exception as e:
            print(f"[plan] save failed: {e}")
        yield sse({"type": "plan_approval", "interrupt_id": f"plan_{trace_id}", "plan": text,
                   "trace_id": trace_id})
    total_ms = (time.time() - t_start) * 1000
    ok = all(not t["error"] for t in tool_traces)
    trace = {"trace_id": trace_id, "thread_id": thread_id, "at": _now_iso(),
             "agent": "TripPilot", "engine": "deepagents",
             "llm_provider": llm.provider, "llm_model": f"{llm.provider}/{llm.model}",
             "input": user_input, "output": text, "tools": tool_traces,
             "latency_ms": round(total_ms, 1),
             "input_tokens": budget.input_tokens or estimate_tokens(user_input),
             "output_tokens": budget.output_tokens or estimate_tokens(text),
             "usage": budget.usage(),
             "eval": {"tool_success": ok, "tool_count": len(tool_traces), "scores": {}}}
    trace["eval"]["scores"] = run_eval_scorers(trace)
    save_trace(trace)
    log_run(trace)
    _budgets.record_thread(thread_id, budget.tokens, budget.cost_usd)
    lf_end(agent_span, output=text)
    if lf is not None:
        try:
            lf.score(name="tool_success", value=1 if ok else 0, trace_id=root_lf_id)
            lf.score_all(trace["eval"]["scores"], trace_id=root_lf_id)
            lf.update(output=text)
            _langfuse.flush()  # type: ignore[union-attr]
            # The langchain handler batches on its OWN client — flush it too,
            # or spans die in the buffer on the next backend restart.
            hc = getattr(handler, "_langfuse_client", None)
            if hc is not None and hasattr(hc, "flush"):
                hc.flush()
        except Exception as e:
            print(f"[lf-err] score: {e}")
    url = _lf_url(root_lf_id)
    window = _models.capabilities(llm.provider, llm.model).get("context_window") or 0
    if window and budget.peak_input > 0.8 * window:
        _NEEDS_COMPACT.add(thread_id)  # compacted before the chat's next turn
    if not plan_pending:
        stop = await asyncio.to_thread(_hooks.run, "Stop", {"session_id": thread_id, "last_assistant_message": text,
                                                            "stop_hook_active": stop_hook_active})
        if stop.block and not stop_hook_active:
            # A Stop hook asked for more work: continue once in the same turn.
            yield sse({"type": "notice", "kind": "hook", "message": f"Checking one more thing: {stop.reason}"})
            async for e in run_deep(agent, llm, stop.reason, thread_id, continuing=True, stop_hook_active=True):
                yield e
            return
    yield sse({"type": "done", "trace_id": trace_id, "latency_ms": round(total_ms, 1),
               "status": "awaiting_plan" if plan_pending else "complete", "usage": budget.usage(),
               **({"langfuse_url": url} if url else {})})
    # Chips come after done: the answer is final and the UI is free while they're written.
    yield sse({"type": "suggestions",
               "items": await smart_followups(llm, user_input, text, [t["tool"] for t in tool_traces]),
               "trace_id": trace_id})

async def stream_legacy_events(user_input: str, thread_id: str,
                               provider: Optional[str] = None, model: Optional[str] = None,
                               files: Optional[List[str]] = None):
    llm = LLMClient(provider, model)
    trace_id = uuid.uuid4().hex[:12]
    t_start = time.time()
    tool_traces: List[Dict[str, Any]] = []
    shown_urls: set = set()  # run-total source budget (MAX_RUN_SOURCES)
    # Langfuse: every run = 1 trace → visible at cloud.langfuse.com → Traces → bloo_agent_execution
    lf = lf_trace("bloo_agent_execution", thread_id, input=user_input,
                  metadata={"local_trace_id": trace_id, "provider": llm.provider, "model": llm.model})
    agent_span = lf_span(lf, "TripPilot (mock)", input=user_input)

    yield sse({"type": "agent_start", "agent": "TripPilot (mock)",
               "trace_id": trace_id, "thread_id": thread_id,
               "llm_provider": llm.provider, "llm_model": llm.model,
               "langfuse": _langfuse is not None})
    # AGENTIC LOOP: keep planning → acting → observing until the model writes the
    # final answer (tool_calls=[]) or MAX_ROUNDS is hit. Streams every step to UI.
    MAX_ROUNDS, MAX_TOOLS = 4, 4
    _imgs = load_upload_images(files or []) if files else []
    _prefix = "".join(f"[attached image: {im['name']}] " for im in _imgs)
    convo: List[Dict[str, str]] = ([{"role": m["role"], "content": m["content"]}
                                    for m in thread_history_msgs(thread_id)[-MAX_HISTORY:]]
                                   + [{"role": "user", "content": _with_date(_prefix + user_input)}])
    plan: Dict[str, Any] = {"text": "", "tool_calls": [], "usage": {}, "model": llm.model}
    usage: Dict[str, Any] = {}
    tools_used = 0
    for round_no in range(1, MAX_ROUNDS + 1):
        plan = await llm.generate_with_tools(convo)
        if plan.get("interrupt_test") and round_no == 1:
            for iv in plan["interrupt_test"]:
                yield sse({"type": "approval_required", "interrupt_id": f"test-{iv['tool']}",
                           "tool": iv["tool"], "args": iv.get("args", {}),
                           "description": iv.get("description", ""), "trace_id": trace_id})
            yield sse({"type": "done", "trace_id": trace_id, "latency_ms": 0.0,
                       "status": "awaiting_approval"})
            return
        usage = plan.get("usage", {}) or usage
        if lf is not None:
            try:
                lf.generation(name=f"planner-r{round_no}", model=plan.get("model", llm.model),
                              input=convo[-1]["content"][:2000], output=plan.get("text", ""),
                              usage={"input": usage.get("input", 0), "output": usage.get("output", 0)})
            except Exception as e:
                print(f"[lf-err] generation: {e}")
        calls = [c for c in (plan.get("tool_calls") or []) if c.get("name") in TOOLS]
        if not calls or tools_used >= MAX_TOOLS:
            break
        yield sse({"type": "round_start", "round": round_no, "trace_id": trace_id})
        round_results = []
        for call in calls[:2]:
            name, args = call.get("name", ""), call.get("args", {}) or {}
            tools_used += 1
            lid = uuid.uuid4().hex[:12]
            tool_span = lf_span(agent_span or lf, f"tool:{name}", input=args)
            # sub-agent framing for research (delegation visibility)
            if name in ("web_lookup",):
                sub = f"sub_{uuid.uuid4().hex[:6]}"
                yield sse({"type": "subagent_start", "id": lid, "parent_id": None,
                           "agent": "Research Sub-agent",
                           "parent": "TripPilot",
                           "sub_id": sub, "task": args})
            yield sse({"type": "tool_call_start", "id": lid, "parent_id": None,
                       "tool": name, "args": args, "started_at": _now_iso(),
                       "trace_id": trace_id})
            result, latency_ms, err = await execute_tool(name, args)
            tool_traces.append({"tool": name, "args": args, "result": result,
                                "latency_ms": round(latency_ms, 1), "error": err})
            round_results.append({"tool": name, "result": result, "error": err})
            lf_end(tool_span, output={"latency_ms": round(latency_ms, 1), "error": err})
            if err:
                yield sse({"type": "tool_call_error", "id": lid, "parent_id": None,
                           "tool": name, "error": err, "trace_id": trace_id})
            else:
                end_ev: Dict[str, Any] = {"type": "tool_call_end", "id": lid, "parent_id": None,
                           "tool": name, "result": result,
                           "latency_ms": round(latency_ms, 1), "trace_id": trace_id}
                srcs = _budget_sources(_extract_sources(name, args, result), shown_urls)
                if srcs:
                    end_ev["sources"] = srcs
                art = _extract_artifact(name, result)
                if art:
                    end_ev["artifact"] = art
                    yield sse({"type": "artifact", **art, "trace_id": trace_id})
                trip = _extract_trip(name, result)
                if trip:
                    end_ev["trip"] = trip
                    try:
                        from tools import db as _db2
                        _db2.link_thread_trip(thread_id, trip.get("trip_id", ""))
                    except Exception:
                        pass
                    yield sse({"type": "trip_update", **trip, "trace_id": trace_id})
                yield sse(end_ev)
            if name in ("web_lookup",):
                yield sse({"type": "subagent_end", "id": lid, "parent_id": None,
                           "agent": "Research Sub-agent", "trace_id": trace_id})
            if tools_used >= MAX_TOOLS:
                break
        # feed observations back so the next round refines or finalizes
        convo.append({"role": "assistant",
                      "content": f"[round {round_no} tool results] {json.dumps(round_results)[:3000]}"})
        convo.append({"role": "user",
                      "content": "Continue. If the results answer the user's question, set tool_calls=[] "
                                 "and write the FINAL answer in text (with sources). Otherwise refine with "
                                 "better tool queries (max 2 calls)."})

    text = plan.get("text", "")
    img_tag = "".join(f" [image: {im['name']}]" for im in load_upload_images(files or [])) if files else ""
    thread_remember(thread_id, "user", user_input + img_tag)
    if text:
        thread_remember(thread_id, "assistant", text)
    try:
        from tools import db as _db
        _db.upsert_thread(thread_id, thread_title_for(user_input))
    except Exception:
        pass
    # stream text in chunks so UI types it out
    for i in range(0, len(text), 60):
        yield sse({"type": "text_delta", "content": text[i:i + 60], "trace_id": trace_id})
        await asyncio.sleep(0.01)

    total_ms = (time.time() - t_start) * 1000
    ok = all(not t["error"] for t in tool_traces)
    trace = {"trace_id": trace_id, "thread_id": thread_id, "at": _now_iso(),
             "agent": "TripPilot (mock)", "llm_provider": llm.provider, "llm_model": plan.get("model", llm.model),
             "input": user_input, "output": text, "tools": tool_traces,
             "latency_ms": round(total_ms, 1),
             "input_tokens": usage.get("input", estimate_tokens(user_input)),
             "output_tokens": usage.get("output", estimate_tokens(text)),
             "eval": {"tool_success": ok, "tool_count": len(tool_traces), "scores": {}}}
    trace["eval"]["scores"] = run_eval_scorers(trace)
    save_trace(trace)
    log_run(trace)
    for h in hooks.eval_hooks:
        try:
            r = h(trace)
            if inspect.isawaitable(r):
                await r
        except Exception as e:
            print(f"[hook-eval-err] {e}")
    # Langfuse: close span + score the trace (evals visible in dashboard)
    lf_end(agent_span, output=text)
    if lf is not None:
        try:
            lf.score(name="tool_success", value=1 if ok else 0)
            lf.score_all(trace["eval"]["scores"])
            lf.update(output=text, metadata={"tool_count": len(tool_traces), "latency_ms": round(total_ms, 1)})
            _langfuse.flush()  # type: ignore[union-attr]
        except Exception as e:
            print(f"[lf-err] score: {e}")
    yield sse({"type": "done", "trace_id": trace_id, "latency_ms": round(total_ms, 1),
               "status": "complete"})
    yield sse({"type": "suggestions",
               "items": await smart_followups(llm, user_input, text, [t["tool"] for t in tool_traces]),
               "trace_id": trace_id})

# ------------------------------------------------------------------- app
def _ensure_pam_token() -> str:
    tok = os.getenv("PAM_TOKEN", "").strip()
    if not tok:
        import secrets
        tok = secrets.token_urlsafe(32)
        _save_dotenv({"PAM_TOKEN": tok})
        print("[pam] generated PAM_TOKEN (see backend/.env)")
    return tok

_PAM_TOKEN = _ensure_pam_token()

app = FastAPI(title="TripPilot Engine")
import demo as _demo
from fastapi.middleware.cors import CORSMiddleware as _CM

if _demo.enabled():
    # Hosted public demo: token + rate limit + daily caps. Added BEFORE CORS so CORS stays
    # outermost and 401/429 replies still carry CORS headers the browser can read.
    from starlette.middleware.base import BaseHTTPMiddleware as _BHM
    from fastapi.responses import JSONResponse as _JR

    async def _demo_gate(request, call_next):
        refused = _demo.check(request.method, request.url.path, request.headers,
                              request.query_params, _demo.client_ip(request))
        if refused:
            return _JR({"ok": False, "error": refused[1]}, status_code=refused[0])
        return await call_next(request)

    app.add_middleware(_BHM, dispatch=_demo_gate)
    app.add_middleware(_CM, allow_origins=_demo.frontend_origins(),
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["Content-Type", "X-Demo-Token", "X-PAM-Token"])
else:
    app.add_middleware(_CM, allow_origins=["http://127.0.0.1:8201", "http://localhost:8201"],
                       allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def _token_gate(request, call_next):
    if _demo.enabled():  # the demo gate above replaces the PAM_TOKEN gate (that token stays private)
        return await call_next(request)
    if request.method not in ("GET", "OPTIONS"):  # OPTIONS = CORS preflight, always open
        want = os.getenv("PAM_TOKEN", "")
        bearer = request.headers.get("authorization", "")
        got = request.headers.get("x-pam-token") or (bearer[7:] if bearer.lower().startswith("bearer ") else "")
        if not want or got != want:
            from fastapi.responses import JSONResponse
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    return await call_next(request)

@app.on_event("startup")
def _demo_startup_log() -> None:
    if _demo.enabled():
        print(f"[demo] DEMO_MODE on; rss={_demo.rss_mb()} MB; origins={_demo.frontend_origins()}; "
              f"token_set={bool(os.getenv('DEMO_ACCESS_TOKEN'))}")

@app.get("/api/health")
def health():
    return {"ok": True, "provider": default_llm.provider, "model": default_llm.model,
            "engine": ("deepagents" if _DEEP_OK else "legacy"),
            "tools": sorted(TOOLS.keys()),
            "skills": [s["id"] for s in load_skills()],
            "langfuse": _langfuse is not None, "langfuse_status": _LF_REASON}

@app.get("/")
def root():
    return {"service": "Bloo Agent Engine", "ok": True, "engine": ("deepagents" if _DEEP_OK else "legacy"),
            "docs": "/docs", "health": "/api/health", "providers": "/api/providers",
            "tools": "/api/tools", "threads": "/api/threads",
            "app": "open the chat UI at http://127.0.0.1:8201/"}

@app.get("/api/providers")
def list_providers():
    """Free-model dropdown data: providers, key status, models + verified flags."""
    return {"default": {"provider": _settings.default_model()[0],
                        "model": _settings.default_model()[1]},
            "providers": providers_status()}

def _hook_judge(prompt: str) -> str:
    """Model for `prompt` hooks: the fast model of the default provider."""
    llm = LLMClient(None, None)
    if llm.provider == "mock":
        raise RuntimeError("no model configured")
    out = _fast_chat_model(llm.provider, llm.model).invoke(prompt)
    return _split_thoughts(getattr(out, "content", out))[0]


def _hook_observer(h, event, out, ms, err) -> None:
    """Every hook run is a Langfuse span in the chat's session (best effort)."""
    if _langfuse is None:
        return
    try:
        from langfuse import propagate_attributes
        with propagate_attributes(session_id=str(event.get("session_id") or ""), trace_name=f"hook:{h.event}",
                                  tags=["hook", h.event, h.type]):
            obs = _langfuse.start_observation(name=f"hook:{h.event}:{h.type}", as_type="span",
                                              input={"matcher": h.matcher, "tool": event.get("tool_name")})
            obs.update(output=out if err is None else {"error": err},
                       metadata={"ms": round(ms, 1), "failMode": h.fail_mode})
            obs.end()
    except Exception as e:
        print(f"[lf-err] hook span: {e}")


_hooks.set_judge(_hook_judge)
_hooks.set_observer(_hook_observer)


class MemoryFact(BaseModel):
    text: str


@app.get("/api/memory")
def memory_list():
    """Lasting facts TripPilot remembers about the user (newest last)."""
    return {"facts": _memory.store().list()}


@app.post("/api/memory")
def memory_add(body: MemoryFact):
    return _memory.store().add(body.text, source="user")


@app.put("/api/memory/{fid}")
def memory_edit(fid: str, body: MemoryFact):
    f = _memory.store().update(fid, body.text)
    if f is None:
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False, "error": "no such fact"}, status_code=404)
    return {"ok": True, "fact": f}


@app.delete("/api/memory/{fid}")
def memory_delete(fid: str):
    return {"ok": _memory.store().delete(fid)}


@app.delete("/api/memory")
def memory_purge():
    """Delete everything TripPilot remembers (GDPR-style purge)."""
    return {"ok": True, "deleted": _memory.store().purge()}


@app.get("/api/memory/export")
def memory_export():
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(_memory.store().export_markdown(), media_type="text/markdown")


# ------------------------------------------------------- Markdown HTTP tools (http_tools/*.md)
_MD_TOOLS: set = set()
_MD_PROBLEMS: List[str] = []


def _load_md_tools() -> List[str]:
    """(Re)register every http_tools/*.md as a tool, like the Python ones."""
    global _MD_PROBLEMS
    for n in _MD_TOOLS:
        TOOLS.pop(n, None)
        TOOL_FILES.pop(n, None)
        _perms.RISK_TIERS.pop(n, None)
        _guard.UNTRUSTED_TOOLS.discard(n)
    _MD_TOOLS.clear()
    specs, _MD_PROBLEMS = _mdx.load_http_tools(set(TOOLS))
    for s in specs:
        fn = _mdx.make_http_tool(s)
        TOOLS[s["name"]] = {"fn": fn, "description": s["description"], "signature": str(fn.__signature__)}
        TOOL_FILES[s["name"]] = f"http_tools/{s['name']}.md"
        if s["risk"] != "read":
            _perms.RISK_TIERS[s["name"]] = s["risk"]
        _guard.UNTRUSTED_TOOLS.add(s["name"])  # third-party API output is data, not instructions
        _MD_TOOLS.add(s["name"])
    return _MD_PROBLEMS


_load_md_tools()

# ------------------------------------------------------- MCP (server + client)
_MCP_SERVER = _mcpb.build_server(TOOLS, _perms.RISK_TIERS, AGENT_EXCLUDED_TOOLS)
app.mount("/mcp", _MCP_SERVER.streamable_http_app())
_MCP_STACK = None
_MCP_TOOLS: Optional[List[Any]] = None
_MCP_STATUS: Dict[str, Any] = {"problems": [], "servers": {}}
_MCP_LOCK = asyncio.Lock()


@app.on_event("startup")
async def _start_mcp_server() -> None:
    global _MCP_STACK
    from contextlib import AsyncExitStack
    _MCP_STACK = AsyncExitStack()
    await _MCP_STACK.enter_async_context(_MCP_SERVER.session_manager.run())


@app.on_event("shutdown")
async def _stop_mcp_server() -> None:
    if _MCP_STACK is not None:
        await _MCP_STACK.aclose()


async def _mcp_client_tools(reload: bool = False) -> List[Any]:
    """Tools from remote MCP servers in mcp.json (loaded once; /mcp reload refreshes)."""
    global _MCP_TOOLS, _MCP_STATUS
    async with _MCP_LOCK:
        if _MCP_TOOLS is None or reload:
            try:
                _MCP_TOOLS, _MCP_STATUS = await _mcpb.load_tools(_perms.RISK_TIERS, _guard.UNTRUSTED_TOOLS)
                for tl in _MCP_TOOLS:  # description overrides apply to MCP tools too
                    tl.description = _admin.tool_description(tl.name, tl.description)
            except Exception as e:
                _MCP_TOOLS, _MCP_STATUS = [], {"problems": [f"MCP client failed: {e}"], "servers": {}}
        return list(_MCP_TOOLS)


@app.get("/api/mcp")
async def mcp_status():
    """MCP: this backend's server endpoint and the remote servers the agent uses."""
    await _mcp_client_tools()
    return {"server": {"url": "/mcp/", "tools": sorted(t.name for t in await _MCP_SERVER.list_tools())},
            "client": {**_MCP_STATUS, "tools": sorted(t.name for t in (_MCP_TOOLS or []))}}


# ------------------------------------------------------- background / scheduled / event runs
_BG_TASKS: Dict[str, "asyncio.Task"] = {}
_BG_WAIT_SECONDS = 600  # a background run waits this long for its chat to be free


def start_background(prompt: str, thread_id: Optional[str] = None, kind: str = "background",
                     source: str = "", provider: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    """Run `prompt` without a connected client; it records to the chat and notifies when done."""
    from tools import db as _db
    rid = "r_" + uuid.uuid4().hex[:8]
    tid = thread_id or "t_" + uuid.uuid4().hex[:6]
    if not thread_id:
        label = {"scheduled": "Scheduled", "event": "Triggered"}.get(kind, "Background")
        _db.upsert_thread(tid, thread_title_for(prompt) or prompt[:60])
        _db.update_thread_meta(tid, custom_title=f"{label}: {prompt.strip()[:60]}")
    _db.add_run(rid, tid, kind, prompt, source)
    _BG_TASKS[rid] = asyncio.get_running_loop().create_task(
        _run_background(rid, tid, prompt, provider, model))
    return _db.get_run(rid) or {}


async def _run_background(rid: str, tid: str, prompt: str, provider: Optional[str], model: Optional[str]) -> None:
    from tools import db as _db
    status, trace_id, text, rec, have_slot = "error", "", "", None, False
    try:
        waited = 0.0
        while True:
            busy = await _acquire_run_slot(tid)
            if not busy:
                have_slot = True
                break
            if waited >= _BG_WAIT_SECONDS:
                raise RuntimeError(busy)
            await asyncio.sleep(5)
            waited += 5 + _THREAD_QUEUE_WAIT
        _db.update_run(rid, status="running", started_at=_now_iso())
        message = _guard.mask_input(prompt)[0] if _settings.get("guardrails.maskInput", True) else prompt
        rec = TurnRecorder.new_turn(tid, message)
        async for frame in stream_agent_events(message, tid, provider, model):
            rec.feed(frame)
            try:
                ev = json.loads(frame[6:])
            except Exception:
                continue
            if ev.get("type") == "text_delta":
                text += str(ev.get("content") or "")
            elif ev.get("type") == "done":
                status = str(ev.get("status") or "complete")
                trace_id = str(ev.get("trace_id") or trace_id)
    except asyncio.CancelledError:
        status = "cancelled"
    except Exception as e:
        print(f"[background] {rid} failed: {e}")
        status, text = "error", f"{e}"[:300]
    finally:
        if rec is not None:
            rec.flush(interrupted=status in ("cancelled", "error"))
        if have_slot:
            _release_run_slot(tid)
        _BG_TASKS.pop(rid, None)
    _db.update_run(rid, status=status, trace_id=trace_id, summary=text.strip()[:300], finished_at=_now_iso())
    await _notify(status, prompt, tid, rid)


async def _notify(status: str, prompt: str, tid: str, rid: str) -> None:
    """In-app notification, Notification hook, and email when PAM_NOTIFY_EMAIL is set."""
    from tools import db as _db
    msg = _runs.notification_for(status, prompt)
    _db.add_notification(status, msg, tid, rid)
    await asyncio.to_thread(_hooks.run, "Notification", {"session_id": tid, "message": msg, "run_id": rid})
    to = os.getenv("PAM_NOTIFY_EMAIL", "").strip()
    if to and "gmail_send" in TOOLS:
        try:
            await asyncio.to_thread(TOOLS["gmail_send"]["fn"], to, msg[:120],
                                    f"{msg}\n\nOpen TripPilot to see it: http://127.0.0.1:8201/ (chat {tid})")
        except Exception as e:
            print(f"[notify] email failed: {e}")


def _scheduler_tick(now: Optional[datetime] = None) -> List[str]:
    """Start every due schedule once; returns the run ids started."""
    from tools import db as _db
    now = now or datetime.now().astimezone()
    started = []
    for s in _db.list_schedules():
        if not s.get("enabled") or not s.get("next_run"):
            continue
        if datetime.fromisoformat(s["next_run"]) <= now:
            r = start_background(s["prompt"], s.get("thread_id") or None, kind="scheduled", source=s["id"])
            started.append(r.get("id", ""))
            nxt = _runs.parse_cron(s["cron"]).next_after(now)
            _db.update_schedule(s["id"], last_run=now.isoformat(), next_run=nxt.isoformat())
    return started


async def _scheduler_loop() -> None:
    """Start due schedules every PAM_SCHEDULER_INTERVAL seconds (default 30)."""
    while True:
        try:
            _scheduler_tick()
        except Exception as e:
            print(f"[scheduler] {e}")
        await asyncio.sleep(float(os.getenv("PAM_SCHEDULER_INTERVAL", "30")))


@app.on_event("startup")
async def _start_scheduler() -> None:
    if os.getenv("PAM_SCHEDULER", "0" if _demo.enabled() else "1") != "0":
        asyncio.get_running_loop().create_task(_scheduler_loop())


def create_schedule(cron: str, prompt: str, thread_id: str = "") -> Dict[str, Any]:
    from tools import db as _db
    nxt = _runs.parse_cron(cron).next_after(datetime.now().astimezone())
    sid = "s_" + uuid.uuid4().hex[:6]
    _db.add_schedule(sid, cron, prompt.strip(), thread_id, nxt.isoformat())
    return next(s for s in _db.list_schedules() if s["id"] == sid)


class RunRequest(BaseModel):
    message: str
    thread_id: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None


@app.post("/api/runs")
async def create_run(body: RunRequest):
    """Start a background run; poll GET /api/runs/{id} or wait for the notification."""
    return start_background(body.message, body.thread_id, provider=body.provider, model=body.model)


@app.get("/api/runs")
def list_runs_api():
    from tools import db as _db
    return {"runs": _db.list_runs()}


@app.get("/api/runs/{rid}")
def get_run_api(rid: str):
    from fastapi.responses import JSONResponse
    from tools import db as _db
    r = _db.get_run(rid)
    return r if r else JSONResponse({"ok": False, "error": "no such run"}, status_code=404)


@app.post("/api/runs/{rid}/cancel")
def cancel_run(rid: str):
    task = _BG_TASKS.get(rid)
    if task is None:
        return {"ok": False, "error": "That run isn't running."}
    task.cancel()
    return {"ok": True}


@app.post("/api/runs/{rid}/retry")
def retry_run(rid: str):
    from fastapi.responses import JSONResponse
    from tools import db as _db
    r = _db.get_run(rid)
    if not r:
        return JSONResponse({"ok": False, "error": "no such run"}, status_code=404)
    return start_background(r["prompt"], r["thread_id"], kind=r["kind"], source=f"retry:{rid}")


class ScheduleRequest(BaseModel):
    cron: str
    prompt: str
    thread_id: str = ""


@app.get("/api/schedules")
def list_schedules_api():
    from tools import db as _db
    return {"schedules": [{**s, "when": _runs.describe(s["cron"])} for s in _db.list_schedules()]}


@app.post("/api/schedules")
def add_schedule_api(body: ScheduleRequest):
    from fastapi.responses import JSONResponse
    try:
        return create_schedule(body.cron, body.prompt, body.thread_id)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.delete("/api/schedules/{sid}")
def delete_schedule_api(sid: str):
    from tools import db as _db
    return {"ok": _db.delete_schedule(sid)}


class TriggerRequest(BaseModel):
    payload: Dict[str, Any] = {}
    thread_id: Optional[str] = None


@app.post("/api/triggers/{name}")
async def fire_trigger(name: str, body: TriggerRequest):
    """Product events and webhooks: start the run configured for `name` in triggers.json."""
    from fastapi.responses import JSONResponse
    triggers, _ = _runs.load_triggers()
    spec = triggers.get(name)
    if spec is None:
        return JSONResponse({"ok": False, "error": f"no trigger `{name}` in triggers.json"}, status_code=404)
    prompt = _runs.render_trigger(str(spec["prompt"]), body.payload)
    return start_background(prompt, body.thread_id, kind="event", source=name)


@app.get("/api/notifications")
def notifications(unread: int = 0):
    from tools import db as _db
    items = _db.list_notifications(unread_only=bool(unread))
    return {"items": items, "unread": len(_db.list_notifications(unread_only=True, limit=200))}


class ReadRequest(BaseModel):
    ids: List[int] = []


@app.post("/api/notifications/read")
def notifications_read(body: ReadRequest):
    from tools import db as _db
    _db.mark_notifications_read(body.ids or None)
    return {"ok": True}


@app.get("/api/hooks")
def list_hooks():
    """Loaded hooks and any problems in hooks/hooks.json."""
    return _hooks.config().describe()


# ------------------------------------------------------- admin: manage extensions (CLI)
def _admin_reply(res: "_admin.Result", status_bad: int = 400):
    from fastapi.responses import JSONResponse
    ok, msg, extra = res
    body = {"ok": ok, "message": msg, **extra}
    return body if ok else JSONResponse(body, status_code=status_bad)


def _rebuild_agents() -> None:
    """Tools, interrupt_on, skills and prompts are baked into the cached graphs."""
    global _LC_TOOLS_CACHE
    _AGENT_CACHE.clear()
    _LC_TOOLS_CACHE = []


class SkillUpload(BaseModel):
    name: str
    files: Dict[str, str]
    overwrite: bool = False


@app.post("/api/admin/skills")
def admin_add_skill(body: SkillUpload):
    res = _admin.add_skill(body.name, body.files, body.overwrite)
    if res[0]:
        _rebuild_agents()
    return _admin_reply(res)


@app.get("/api/admin/skills/{name}")
def admin_show_skill(name: str):
    return _admin_reply(_admin.show_skill(name), 404)


@app.delete("/api/admin/skills/{name}")
def admin_remove_skill(name: str):
    res = _admin.remove_skill(name)
    if res[0]:
        _rebuild_agents()
    return _admin_reply(res, 404)


class McpServerSpec(BaseModel):
    name: str
    type: str = "http"
    url: str
    headers: Dict[str, str] = {}
    disabled: bool = False
    overwrite: bool = False


@app.get("/api/admin/mcp")
def admin_list_mcp():
    return _admin.list_mcp_servers()


@app.post("/api/admin/mcp")
async def admin_add_mcp(body: McpServerSpec):
    spec = {"type": body.type, "url": body.url, "headers": body.headers, "disabled": body.disabled or None}
    res = _admin.add_mcp_server(body.name, spec, body.overwrite)
    if res[0]:
        await _mcp_client_tools(reload=True)
        _rebuild_agents()
        res = (True, res[1], {**res[2], "status": _MCP_STATUS.get("servers", {}).get(body.name, "disabled"),
                              "tools": sorted(t.name for t in (_MCP_TOOLS or [])
                                              if t.name.startswith(f"mcp__{body.name}__"))})
    return _admin_reply(res)


@app.delete("/api/admin/mcp/{name}")
async def admin_remove_mcp(name: str):
    res = _admin.remove_mcp_server(name)
    if res[0]:
        await _mcp_client_tools(reload=True)
        _rebuild_agents()
    return _admin_reply(res, 404)


class HookSpec(BaseModel):
    event: str
    matcher: str = ""
    type: str
    url: str = ""
    function: str = ""
    prompt: str = ""
    timeout: float = 10
    failMode: str = "open"


@app.post("/api/admin/hooks")
def admin_add_hook(body: HookSpec):
    handler = {"type": body.type, "url": body.url, "function": body.function, "prompt": body.prompt,
               "timeout": body.timeout, "failMode": body.failMode}
    res = _admin.add_hook(body.event, handler, body.matcher)
    if res[0]:
        _hooks.reload_config()
    return _admin_reply(res)


@app.delete("/api/admin/hooks/{ref}")
def admin_remove_hook(ref: str):
    res = _admin.remove_hook(ref)
    if res[0]:
        _hooks.reload_config()
    return _admin_reply(res, 404)


@app.get("/api/admin/hook-functions")
def admin_hook_functions():
    return {"functions": {n: (f.__doc__ or "").strip().splitlines()[0] if f.__doc__ else ""
                          for n, f in sorted(_hooks.HOOK_FUNCTIONS.items()) if not n.startswith("_")},
            "events": list(_hooks.EVENTS)}


class RuleChange(BaseModel):
    kind: str   # allow | ask | deny | locked
    rule: str
    remove: bool = False


@app.post("/api/admin/permissions")
def admin_permissions(body: RuleChange):
    res = _admin.change_rule(body.kind, body.rule, add=not body.remove)
    if res[0]:
        _perms.reload_policy()
        _rebuild_agents()
    return _admin_reply(res)


class SettingChange(BaseModel):
    key: str
    value: Optional[str] = None   # JSON or plain text; omit with unset=True
    local: bool = False           # settings.local.json instead of settings.json
    unset: bool = False


@app.get("/api/settings")
def get_settings():
    """Merged settings (built-in → settings.json → settings.local.json → env), with sources."""
    return _settings.live().describe()


@app.post("/api/admin/settings")
def admin_settings(body: SettingChange):
    if body.unset:
        ok, msg = _settings.unset_key(body.key, local=body.local)
    elif body.value is None:
        ok, msg = False, "Give a value, or unset."
    else:
        ok, msg = _settings.set_key(body.key, body.value, local=body.local)
    if ok:
        _perms.reload_policy()
        _hooks.reload_config()
        _rebuild_agents()
    return _admin_reply((ok, msg, {"settings": _settings.live().describe()}))


class SettingsFile(BaseModel):
    text: str
    local: bool = False


@app.get("/api/admin/settings/file")
def admin_settings_file(local: bool = False):
    return {"text": _settings.read_file(local), "local": local}


@app.put("/api/admin/settings/file")
def admin_settings_file_put(body: SettingsFile):
    ok, msg = _settings.write_file(body.text, body.local)
    if ok:
        _perms.reload_policy()
        _hooks.reload_config()
        _rebuild_agents()
    return _admin_reply((ok, msg, {}))


@app.get("/api/threads/{tid}/snapshot")
async def thread_snapshot(tid: str):
    """The config this chat runs on, and what changed since (refresh to adopt it)."""
    from tools import db as _db
    cur = _snap.load(_db.thread_snapshot(tid) or "")
    latest = await _capture_snapshot()
    return {"thread_id": tid, "enabled": bool(_settings.live().get("sessionSnapshot", True)),
            "snapshot": cur.summary() if cur else None, "latest": latest.id,
            "outdated": bool(cur and cur.id != latest.id),
            "changes": _snap.diff(cur, latest) if cur else [], "mode": _thread_mode(tid)}


@app.post("/api/threads/{tid}/snapshot/refresh")
async def thread_snapshot_refresh(tid: str):
    return await refresh_snapshot(tid)


def _prompt_sources() -> Dict[str, Any]:
    from agent import prompts as _prompts
    from agent.lf_prompts import get_prompt_text
    out = {}
    for key, name in _admin.PROMPT_KEYS.items():
        local = _admin.prompt_override(key)
        text, ver = get_prompt_text(_langfuse, name)
        src = "local override" if local else ("langfuse" if ver else "built-in")
        out[key] = {"name": name, "source": src, "version": "local" if local else ver,
                    "text": (local or text).strip()}
    return out


@app.get("/api/admin/prompts")
def admin_prompts():
    """The four base system prompts: where each comes from and its text."""
    return {"prompts": _prompt_sources(), "langfuse": _langfuse is not None}


@app.get("/api/admin/prompts/{key}")
def admin_prompt(key: str, full: int = 0):
    """One base prompt, or (full=1) exactly what the agent gets after the code-added rules."""
    from fastapi.responses import JSONResponse
    src = _prompt_sources().get(key)
    if src is None:
        return JSONResponse({"ok": False, "message": f"Unknown prompt `{key}`."}, status_code=404)
    if full:
        texts, _ = _trip_prompts()
        src = {**src, "text": texts[key],
               "note": "Each message also gets a context line (date, remembered facts); the skills index "
                       "and tool list are added by Deep Agents at run time."}
    return src


class PromptEdit(BaseModel):
    text: str
    local: bool = False  # save prompts/<key>.md instead of publishing to Langfuse


def _reload_prompts() -> None:
    from agent.lf_prompts import refresh_prompts
    refresh_prompts()
    _rebuild_agents()


@app.put("/api/admin/prompts/{key}")
def admin_edit_prompt(key: str, body: PromptEdit):
    res = _admin.save_prompt(key, body.text, None if body.local else _langfuse)
    if res[0]:
        _reload_prompts()
    return _admin_reply(res)


@app.delete("/api/admin/prompts/{key}")
def admin_reset_prompt(key: str):
    res = _admin.reset_prompt(key)
    if res[0]:
        _reload_prompts()
    return _admin_reply(res, 404)


class TextBody(BaseModel):
    text: str


@app.get("/api/admin/instructions")
def admin_instructions():
    return {"path": str(_admin.instructions_path().name), "text": _admin.read_instructions()}


@app.put("/api/admin/instructions")
def admin_edit_instructions(body: TextBody):
    res = _admin.save_instructions(body.text)
    if res[0]:
        _rebuild_agents()
    return _admin_reply(res)


def _tool_rows() -> List[Dict[str, Any]]:
    pol = _perms.policy()
    rows = []
    for name, spec in sorted(TOOLS.items()):
        rows.append({"name": name, "source": "markdown" if name in _MD_TOOLS else "built-in",
                     "original": (spec.get("description") or "").strip(),
                     "signature": spec.get("signature", "")})
    for tl in _MCP_TOOLS or []:
        rows.append({"name": tl.name, "source": "mcp:" + tl.name.split("__")[1],
                     "original": (tl.description or "").strip(), "signature": ""})
    for r in rows:
        n = r["name"]
        r["tier"] = _perms.RISK_TIERS.get(n, "read")
        r["decision"] = "off" if n in AGENT_EXCLUDED_TOOLS else {"deny": "off", "ask": "asks", "allow": "on"}[pol.decide(n)]
        r["description"] = _admin.tool_description(n, r["original"])
        r["edited"] = n in _admin.tool_overrides()
        r["circuit_open_s"] = int(_rel.BREAKER.open_for(n))
        r["locked_off"] = n in AGENT_EXCLUDED_TOOLS
    return rows


@app.get("/api/admin/tools")
async def admin_tools():
    """Every tool the agent could use: source, risk tier, on/asks/off, description."""
    await _mcp_client_tools()
    return {"tools": _tool_rows()}


@app.get("/api/admin/tools/{name}")
async def admin_tool(name: str):
    from fastapi.responses import JSONResponse
    await _mcp_client_tools()
    row = next((r for r in _tool_rows() if r["name"] == name), None)
    if row is None:
        return JSONResponse({"ok": False, "message": f"No tool `{name}`."}, status_code=404)
    tl = next((t for t in lc_tools() + list(_MCP_TOOLS or []) if t.name == name), None)
    try:
        row["args"] = (tl.args if tl is not None else {})
    except Exception:
        row["args"] = {}
    return row


@app.put("/api/admin/tools/{name}")
async def admin_edit_tool(name: str, body: TextBody):
    await _mcp_client_tools()
    res = _admin.set_tool_description(name, body.text, {r["name"] for r in _tool_rows()})
    if res[0]:
        await _mcp_client_tools(reload=True)
        _rebuild_agents()
    return _admin_reply(res)


@app.delete("/api/admin/tools/{name}")
async def admin_reset_tool(name: str):
    res = _admin.reset_tool(name)
    if res[0]:
        await _mcp_client_tools(reload=True)
        _rebuild_agents()
    return _admin_reply(res, 404)


class InstallBody(BaseModel):
    text: str
    filename: str = ""
    kind: Optional[str] = None
    overwrite: bool = False
    files: Dict[str, str] = {}  # extra skill files (references/…) when installing a skill folder


@app.post("/api/admin/install")
async def admin_install(body: InstallBody):
    """Install one extension .md: agent, tool, mcp, hook or skill (agent/md_ext.py)."""
    await _mcp_client_tools()
    known = set(TOOLS) | {t.name for t in (_MCP_TOOLS or [])}
    res = _admin.install_md(body.text, body.filename, body.kind, body.overwrite, known_tools=known,
                            taken_tools=known, extra_files=body.files or None)
    if res[0]:
        kind = res[2].get("kind")
        if kind == "tool":
            _load_md_tools()
        elif kind == "mcp":
            await _mcp_client_tools(reload=True)
        elif kind == "hook":
            _hooks.reload_config()
        _rebuild_agents()
    return _admin_reply(res)


@app.get("/api/admin/export/{kind}/{name}")
def admin_export(kind: str, name: str):
    return _admin_reply(_admin.export_md(kind, name), 404)


@app.get("/api/admin/agents")
async def admin_agents():
    """Built-in sub-agents plus agents/*.md ones."""
    await _mcp_client_tools()
    md, problems = _mdx.load_agents(set(TOOLS) | {t.name for t in (_MCP_TOOLS or [])})
    builtin = [{"name": n, "source": "built-in", "description": d} for n, d in (
        ("destination_researcher", "Research a destination: guide sections, top places, areas to stay"),
        ("logistics_planner", "Per-day weather, routes, currency and budget tables"),
        ("booking_agent", "Sandbox hotel and cab bookings (approval required)"))]
    return {"agents": builtin + [{**a, "source": f"agents/{a['name']}.md"} for a in md], "problems": problems}


@app.delete("/api/admin/agents/{name}")
def admin_remove_agent(name: str):
    res = _admin.remove_md("agent", name)
    if res[0]:
        _rebuild_agents()
    return _admin_reply(res, 404)


@app.delete("/api/admin/md-tools/{name}")
def admin_remove_md_tool(name: str):
    res = _admin.remove_md("tool", name)
    if res[0]:
        _load_md_tools()
        _rebuild_agents()
    return _admin_reply(res, 404)


@app.get("/api/admin/doctor")
async def admin_doctor():
    """Every extension file's problems, plus MCP server health."""
    await _mcp_client_tools(reload=True)
    probs = _admin.doctor()
    probs["agents"] = _mdx.load_agents(set(TOOLS) | {t.name for t in (_MCP_TOOLS or [])})[1]
    probs["http_tools"] = _mdx.load_http_tools(set(TOOLS) - _MD_TOOLS)[1]
    probs["settings"] = _settings.reload().problems
    return {"problems": probs, "mcp_servers": _MCP_STATUS.get("servers", {}),
            "skills": [s["name"] for s in load_skills()], "hooks": len(_hooks.config().handlers)}


@app.get("/api/models")
def models_api():
    """Capability registry, roles, per-agent models and certification status."""
    return _models.describe_all(providers_status())


@app.get("/api/circuits")
def circuits():
    """Tools currently skipped by the circuit breaker: {tool: seconds until retry}."""
    return _rel.BREAKER.status()


@app.get("/api/permissions")
async def get_permissions():
    """Active permission policy: rules, where they came from, and any problems found."""
    return _perms.policy().describe()

@app.get("/api/tools")
def list_tools():
    return [{"name": n, "description": m["description"], "signature": m["signature"]} for n, m in TOOLS.items()]

@app.get("/api/skills")
def list_skills():
    return load_skills()


@app.get("/api/skills/problems")
def list_skill_problems():
    """Skill files that were skipped, and why (the /doctor view for skills)."""
    return {"problems": skill_problems(), "instructions": _skills.instruction_sources()}

@app.post("/api/upload")
async def upload_file(f: UploadFile = FastFile(...)):
    """Image upload for vision chat (png/jpg/webp/gif, ≤8MB). Returns file_id."""
    ext = Path(f.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        return {"ok": False, "error": f"only images allowed: {sorted(ALLOWED_EXT)}"}
    data = await f.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        return {"ok": False, "error": f"max {MAX_UPLOAD_MB}MB"}
    fid = uuid.uuid4().hex[:12] + ext
    (UPLOADS_DIR / fid).write_bytes(data)
    return {"ok": True, "file_id": fid, "name": f.filename,
            "url": f"/api/files/{fid}"}

@app.get("/api/files/{fid}")
def get_file(fid: str):
    safe = Path(fid).name
    p = UPLOADS_DIR / safe
    if p.suffix.lower() not in ALLOWED_EXT or not p.exists():
        return {"ok": False, "error": "not found"}
    return FileResponse(p)

@app.get("/api/exports/{name}")
def get_export(name: str):
    from tools.exports import EXPORTS_DIR
    safe = Path(name).name
    if safe != name or ".." in name:
        return {"ok": False, "error": "bad name"}
    p = EXPORTS_DIR / safe
    if p.suffix.lower() not in (".pdf", ".md", ".ics") or not p.exists():
        return {"ok": False, "error": "not found"}
    return FileResponse(p)

@app.get("/api/traces")
def list_traces(limit: int = 20):
    return list(reversed(_traces[-limit:]))

def _all_traces() -> List[Dict[str, Any]]:
    """Memory + persisted traces.jsonl (survives restarts)."""
    out = list(_traces)
    try:
        if TRACE_FILE.exists():
            for line in TRACE_FILE.read_text().splitlines()[-500:]:
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    return out

@app.get("/api/threads")
def list_threads():
    """Sidebar chat history: SQLite threads table + legacy stores."""
    groups: Dict[str, Dict[str, Any]] = {}
    try:
        from tools import db as _db
        for r in _db.list_thread_rows():
            groups[r["id"]] = {"thread_id": r["id"], "title": r.get("title") or r["id"],
                               "count": 0, "last_at": r.get("updated_at", ""),
                               "custom_title": r.get("custom_title") or "",
                               "archived": bool(r.get("archived")),
                               "mode": _row_mode(r)}
    except Exception:
        pass
    try:  # recorded transcripts (survive restarts even when traces are trimmed)
        from tools import db as _dbm
        for mtid, at in _dbm.message_thread_ids():
            g = groups.setdefault(mtid, {"thread_id": mtid, "title": "", "count": 0, "last_at": ""})
            if str(at or "") > g["last_at"]:
                g["last_at"] = str(at)
            first = _dbm.first_user_message(mtid)
            if first and thread_title_for(first):
                g["title"] = first.strip().replace("\n", " ")[:42] + ("…" if len(first.strip()) > 42 else "")
    except Exception:
        pass
    for t in _all_traces():
        tid = t.get("thread_id", "default_thread")
        g = groups.setdefault(tid, {"thread_id": tid, "title": "", "count": 0, "last_at": ""})
        if not g["title"] and t.get("input") and not str(t["input"]).startswith("[resume"):
            title = str(t["input"]).strip().replace("\n", " ")
            g["title"] = title[:42] + ("…" if len(title) > 42 else "")
        g["count"] += 1
        if str(t.get("at", "")) > g["last_at"]:
            g["last_at"] = str(t.get("at", ""))
    rows = sorted(groups.values(), key=lambda g: g["last_at"], reverse=True)
    for g in rows:  # live store has the exact first question as title
        msgs = _thread_msgs.get(g["thread_id"], [])
        first_real = next((m["content"] for m in msgs if m.get("role") == "user"
                           and thread_title_for(m.get("content", ""))), "")
        if first_real:
            title = first_real.strip().replace("\n", " ")
            g["title"] = title[:42] + ("…" if len(title) > 42 else "")
    for g in rows:  # a user rename always wins over derived titles
        custom = g.pop("custom_title", "")
        if custom:
            g["title"] = custom
        g.setdefault("archived", False)
    try:  # sidebar trip identity: destination/dates/budget per chat
        from tools import db as _db3
        for g in rows:
            g["trip"] = _db3.thread_trip(g["thread_id"])
    except Exception:
        pass
    return rows[:50]

async def _cp_history(tid: str, limit: int) -> List[Dict[str, str]]:
    """Read conversation from the LangGraph checkpointer (primary source)."""
    ag = await build_trip_agent_cached(_settings.default_model()[0],
                                       _settings.default_model()[1])
    st = await ag.aget_state({"configurable": {"thread_id": tid}})
    msgs = (st.values or {}).get("messages", []) or []
    pairs = []
    for m in msgs:
        role = getattr(m, "type", "")
        content = getattr(m, "content", "")
        if isinstance(content, list):
            content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
        content = str(content or "").strip()
        if not content:
            continue
        if role == "human":
            pairs.append({"role": "user", "content": _DATE_TAG_RE.sub("", content)})
        elif role == "ai" and not getattr(m, "tool_calls", None):
            pairs.append({"role": "assistant", "content": content})
    return pairs[-limit * 2:]

@app.get("/api/threads/{tid}/pending")
async def thread_pending(tid: str, provider: Optional[str] = None, model: Optional[str] = None):
    """Approvals and questions this chat is paused on (CLI --decide, reconnecting clients)."""
    llm = LLMClient(provider, model)
    if llm.provider == "mock" or not _DEEP_OK:
        return {"pending": []}
    agent = await _agent_for(tid, llm.provider, llm.model)
    return {"pending": await _pending_interrupts(agent, {"configurable": {"thread_id": _cp_thread(tid)}})}


# ------------------------------------------------------- rewind / fork / search / export
SIDE_EFFECT_NOTE = ("Saved trips, emails, reminders and bookings made after that point are not "
                    "undone; they stay as they are.")


def _norm_text(s: str) -> str:
    return " ".join(_DATE_TAG_RE.sub("", s or "").lower().split())


def _content_text(msg: Any) -> str:
    c = getattr(msg, "content", msg)
    if isinstance(c, list):
        c = " ".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
    return str(c or "")


def _turn_needle(user_text: str) -> Optional[str]:
    """What a transcript user message looks like inside the checkpoint (None: not sent to the agent)."""
    if _cmds.parse(user_text or ""):
        return None
    m = re.match(r"^\s*/([a-z0-9-]+)\s+(.*)$", user_text or "", re.S)
    if m and any(s.name == m.group(1) for s in _skills.load_catalog()[0]):
        user_text = m.group(2)  # skill invocations reach the agent without the /name
    n = _norm_text(user_text)[:120]
    return n or None


async def _branch_state(thread_id: str, dropped: List[str], new_cp: str) -> None:
    """Seed checkpointer thread `new_cp` with the agent state from just before the first
    dropped message (latest finished checkpoint that mentions none of them)."""
    llm = LLMClient(None, None)
    if llm.provider == "mock" or not _DEEP_OK:
        return
    agent = await _agent_for(thread_id, llm.provider, llm.model)
    hist = [s async for s in agent.aget_state_history({"configurable": {"thread_id": _cp_thread(thread_id)}})]
    needles = [n for n in (_turn_needle(d) for d in dropped) if n]

    def mentions(snap) -> bool:
        texts = [_norm_text(_content_text(m)) for m in (snap.values or {}).get("messages", [])
                 if getattr(m, "type", "") in ("human", "tool")]
        return any(n in tx for n in needles for tx in texts)

    target = next((s for s in hist if not s.next and not mentions(s)), None)
    if target is not None and (target.values or {}).get("messages"):
        await agent.aupdate_state({"configurable": {"thread_id": new_cp}}, dict(target.values), as_node="model")


def _cut(thread_id: str, keep_turns: int) -> tuple:
    """(all transcript rows, index of the first removed row, removed user texts)."""
    from tools import db as _db
    rows = _db.list_messages(thread_id, limit=2000)
    users = [i for i, m in enumerate(rows) if m["role"] == "user"]
    if keep_turns < 0 or keep_turns >= len(users):
        return rows, None, []
    cut = users[keep_turns]
    return rows, cut, [rows[i]["content"] or "" for i in users[keep_turns:]]


def _reset_thread_memory(thread_id: str, rows: List[Dict[str, Any]]) -> None:
    _thread_msgs[thread_id] = [{"role": m["role"], "content": (m.get("content") or "")[:4000]}
                               for m in rows if m["role"] in ("user", "assistant")][-30:]
    _save_thread_store()


class BranchRequest(BaseModel):
    keep_turns: int  # how many of your messages (from the start) to keep
    edit: bool = False  # fork made by editing your message number keep_turns+1


@app.post("/api/threads/{tid}/rewind")
async def rewind_thread(tid: str, body: BranchRequest):
    """Go back: drop your message number keep_turns+1 and everything after it."""
    from fastapi.responses import JSONResponse
    from tools import db as _db
    busy = await _acquire_run_slot(tid)
    if busy:
        return JSONResponse({"ok": False, "error": busy}, status_code=409)
    try:
        rows, cut, dropped = _cut(tid, body.keep_turns)
        if cut is None:
            return JSONResponse({"ok": False, "error": "Nothing to rewind after that message."}, status_code=400)
        new_cp = f"{tid}~r{uuid.uuid4().hex[:8]}"
        await _branch_state(tid, dropped, new_cp)
        _db.set_thread_checkpoint(tid, new_cp, _thread_summary(tid))
        removed = _db.delete_messages_from(tid, rows[cut]["id"])
        _db.set_pending_plan(tid, "")
        _reset_thread_memory(tid, rows[:cut])
        return {"ok": True, "removed": removed, "note": SIDE_EFFECT_NOTE}
    finally:
        _release_run_slot(tid)


@app.post("/api/threads/{tid}/fork")
async def fork_thread(tid: str, body: BranchRequest):
    """Copy the chat up to (and including) your message number keep_turns into a new chat."""
    from fastapi.responses import JSONResponse
    from tools import db as _db
    rows, cut, dropped = _cut(tid, body.keep_turns)
    if not rows:
        return JSONResponse({"ok": False, "error": "This chat has no messages yet."}, status_code=400)
    kept = rows if cut is None else rows[:cut]
    new_tid = "t_" + uuid.uuid4().hex[:6]
    new_cp = f"{new_tid}~f{uuid.uuid4().hex[:6]}"
    await _branch_state(tid, dropped, new_cp)
    title = (_db.first_user_message(tid) or "chat").strip().replace("\n", " ")[:50]
    _db.upsert_thread(new_tid, title)
    _db.update_thread_meta(new_tid, custom_title=f"{'Edit' if body.edit else 'Fork'}: {title}"[:80])
    _db.set_thread_checkpoint(new_tid, new_cp, _thread_summary(tid))
    _db.set_thread_mode(new_tid, _db.thread_mode(tid))
    _db.set_thread_snapshot(new_tid, _db.thread_snapshot(tid))  # a fork keeps its session's config
    _db.copy_messages(kept, new_tid)
    _db.set_thread_parent(new_tid, tid, body.keep_turns)
    _reset_thread_memory(new_tid, kept)
    return {"ok": True, "thread_id": new_tid, "note": SIDE_EFFECT_NOTE}


@app.get("/api/threads/{tid}/branches")
def thread_branches(tid: str):
    """Branch points in this chat, for the ‹ 1/3 › picker on a message: at your message
    number `turn` (0-based) the chat can switch between `options` (oldest first)."""
    from tools import db as _db
    points: Dict[int, List[Dict[str, Any]]] = {}

    def title_of(t: str) -> str:
        return (_db.first_user_message(t) or t).strip().replace("\n", " ")[:60]
    parent, turn = _db.thread_parent(tid)
    if parent:  # this chat is itself a branch: its siblings at the same message
        sibs = [c for c in _db.thread_children(parent) if c["parent_turn"] == turn]
        points[turn] = [{"thread_id": parent, "title": title_of(parent)}] + \
                       [{"thread_id": c["id"], "title": c["title"]} for c in sibs]
    for c in _db.thread_children(tid):  # branches made from this chat
        opts = points.setdefault(c["parent_turn"], [{"thread_id": tid, "title": title_of(tid)}])
        if all(o["thread_id"] != c["id"] for o in opts):
            opts.append({"thread_id": c["id"], "title": c["title"]})
    return {"thread_id": tid, "branches": [{"turn": t, "options": o, "current": next(
        (i for i, x in enumerate(o) if x["thread_id"] == tid), 0)} for t, o in sorted(points.items())]}


@app.get("/api/threads/search")
def search_threads(q: str = ""):
    """Chats whose title or messages mention q (min 2 characters)."""
    from tools import db as _db
    return {"results": _db.search_messages(q.strip()) if len(q.strip()) >= 2 else []}


@app.get("/api/threads/{tid}/export")
def export_thread(tid: str, format: str = "md"):
    """The chat as Markdown (default) or JSON (full transcript with tool activity)."""
    from fastapi.responses import JSONResponse, PlainTextResponse
    from tools import db as _db
    rows = _db.list_messages(tid, limit=2000)
    if format == "json":
        return JSONResponse({"thread_id": tid, "messages": rows},
                            headers={"Content-Disposition": f'attachment; filename="{tid}.json"'})
    title = (_db.first_user_message(tid) or tid).strip().replace("\n", " ")[:80]
    out = [f"# {title}", "", f"_Exported from TripPilot · chat {tid}_", ""]
    for m in rows:
        if m["role"] == "user":
            out += [f"**You:** {m.get('content') or ''}", ""]
        else:
            tools = [e.get("tool") for e in m.get("events") or []
                     if e.get("type") == "tool_call_start" and e.get("tool") not in ("write_todos", None)]
            if tools:
                out += [f"_Tools: {', '.join(dict.fromkeys(tools))}_", ""]
            out += [f"**TripPilot:** {m.get('content') or ''}", ""]
    return PlainTextResponse("\n".join(out), media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="{tid}.md"'})


@app.get("/api/threads/{tid}/history")
async def thread_history(tid: str, limit: int = 50):
    """Full transcript (text + activity events) when recorded; older threads fall
    back to checkpointer / legacy stores (text only)."""
    try:
        from tools import db as _db
        rows = _db.list_messages(tid, limit * 2)
        if rows:
            return [{"id": f"m{r['id']}", "role": r["role"], "content": r.get("content") or "",
                     **({"events": r.get("events") or []} if r["role"] == "assistant" else {}),
                     "meta": r.get("meta") or {}}
                    for r in rows]
    except Exception as e:
        print(f"[transcript] history read failed: {e}")
    try:
        pairs = await _cp_history(tid, limit)
        # Rescued answers (cap-hit compose / synth) never reach the checkpointer;
        # the thread store has every answer the user actually saw.
        live = _thread_msgs.get(tid) or []
        n_ans = lambda ms: sum(1 for m in ms if m.get("role") == "assistant")
        if pairs and n_ans(live) <= n_ans(pairs):
            return pairs
    except Exception as e:
        print(f"[cp] history fallback: {e}")
    if tid in _thread_msgs and _thread_msgs[tid]:
        return [{"role": m["role"], "content": m["content"]}
                for m in _thread_msgs[tid][-limit * 2:]]
    msgs = []
    for t in _all_traces():
        if t.get("thread_id") != tid:
            continue
        if t.get("input"):
            msgs.append({"role": "user", "content": str(t["input"])})
        if t.get("output"):
            msgs.append({"role": "assistant", "content": str(t["output"])})
    return msgs[-limit * 2:]

@app.get("/api/trips")
def list_saved_trips():
    """Trip panel: saved trips from SQLite (id, title, destination, dates, budget)."""
    try:
        from tools import db as _db
        links = _db.trip_threads()
        return {"trips": [{**t, "thread_id": links.get(t.get("id"))} for t in _db.list_trip_rows()]}
    except Exception as e:
        return {"trips": [], "error": str(e)[:150]}


class ThreadPatch(BaseModel):
    title: Optional[str] = None
    archived: Optional[bool] = None
    mode: Optional[str] = None  # default | accept-writes | plan | autonomous | "" (follow default)


def _set_mode(tid: str, want: str) -> Optional[str]:
    """Change a chat's mode. Returns an error message, or None when set."""
    from tools import db as _db
    want = (want or "").strip()
    if want in ("", "reset", "auto"):
        _db.set_thread_mode(tid, None)
        return None
    m = _settings.norm_mode(want)
    if m is None:
        return f"Unknown mode `{want}`. Modes: {', '.join(_settings.MODES)}."
    if m == "autonomous" and not _settings.current().autonomous_allowed():
        return "Autonomous mode is turned off by your admin (permissions.disableAutonomousMode)."
    _db.set_thread_mode(tid, m)
    return None


@app.patch("/api/threads/{tid}")
def patch_thread(tid: str, body: ThreadPatch):
    """Sidebar rename (user title wins over derived ones) and archive/unarchive."""
    from tools import db as _db
    _db.update_thread_meta(tid, custom_title=body.title, archived=body.archived)
    if body.mode is not None:
        err = _set_mode(tid, body.mode)
        if err:
            from fastapi.responses import JSONResponse
            return JSONResponse({"ok": False, "error": err}, status_code=400)
    return {"ok": True, "thread_id": tid, "mode": _thread_mode(tid)}


@app.delete("/api/threads/{tid}")
def delete_thread(tid: str):
    """Delete a chat: memory + traces (rewrites traces.jsonl without it)."""
    _hooks.run("SessionEnd", {"session_id": tid, "reason": "deleted"})
    _thread_msgs.pop(tid, None)
    _save_thread_store()
    try:
        from tools import db as _db
        _db.delete_thread_row(tid)
        _db.unlink_thread_trips(tid)
        _db.delete_messages(tid)
    except Exception:
        pass
    global _traces
    _traces = [t for t in _traces if t.get("thread_id") != tid]
    try:
        if TRACE_FILE.exists():
            kept = []
            for line in TRACE_FILE.read_text().splitlines():
                try:
                    if json.loads(line).get("thread_id") != tid:
                        kept.append(line)
                except Exception:
                    continue
            TRACE_FILE.write_text("\n".join(kept) + ("\n" if kept else ""))
    except Exception as e:
        return {"ok": False, "error": str(e)[:150]}
    return {"ok": True, "deleted": tid}

@app.get("/api/evals/summary")
def evals_summary():
    n = len(_traces)
    if not n:
        return {"traces": 0}
    ok = sum(1 for t in _traces if t.get("eval", {}).get("tool_success"))
    lat = sorted(t.get("latency_ms", 0) for t in _traces)
    fb = [t for t in _traces if t.get("feedback")]
    scorer_avgs: Dict[str, float] = {}
    for name in EVALS:
        vals = [t.get("eval", {}).get("scores", {}).get(name) for t in _traces]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if vals:
            scorer_avgs[name] = round(sum(vals) / len(vals), 3)
    return {"traces": n, "tool_success_rate": round(ok / n, 3),
            "avg_latency_ms": round(sum(lat) / n, 1), "p95_latency_ms": round(lat[int(len(lat) * 0.95)], 1),
            "feedback_count": len(fb),
            "scorer_avgs": scorer_avgs,
            "avg_human_score": round(sum(t["feedback"]["score"] for t in fb) / len(fb), 2) if fb else None}

class Feedback(BaseModel):
    trace_id: str
    score: int  # 1-5
    comment: str = ""

@app.post("/api/evals/feedback")
def add_feedback(fb: Feedback):
    for t in _traces:
        if t.get("trace_id") == fb.trace_id:
            t["feedback"] = {"score": fb.score, "comment": fb.comment}
            break
    else:
        t = None
    try:
        if _langfuse is not None:
            from agent.lf_prompts import feedback_value
            _langfuse.create_score(trace_id=fb.trace_id, name="user_feedback",
                                   value=feedback_value(fb.score),
                                   comment=f"raw:{fb.score} {fb.comment or ''}"[:500])
            _langfuse.flush()
    except Exception as e:
        print(f"[lf-err] feedback score: {e}")
    return {"ok": True} if t is not None else {"ok": False, "error": "trace not found"}

# ---- travel-only scope: TripPilot refuses non-travel use (no ChatGPT mode) ----
from agent import scope as _scope

TRAVEL_ONLY_NOTE = _scope.REFUSAL
TRAVEL_ONLY_SUGGESTIONS = ["Plan 3 days in Goa, budget ₹20k",
                           "Weekend trip from Mumbai under ₹10k",
                           "5 days in Manali in December"]

_SCOPE_CHATS: Dict[str, Any] = {}


def _scope_context(thread_id: str) -> str:
    """Last user + assistant turn, so follow-ups ("make it cheaper") classify right."""
    msgs = _thread_msgs.get(thread_id, [])[-2:]
    return "\n".join(f"{m.get('role')}: {str(m.get('content', ''))[:400]}" for m in msgs)


def _record_scope(thread_id: str, message: str, d: "_scope.Decision") -> None:
    """Every guard decision is visible in Langfuse: a `scope_guard` guardrail
    trace in the chat's session, tagged by decision/layer, scored in_scope 1/0."""
    if _langfuse is None:
        return
    try:
        from langfuse import propagate_attributes
        with propagate_attributes(session_id=thread_id, trace_name="scope_guard",
                                  tags=["scope", d.label, d.layer]):
            try:
                obs = _langfuse.start_observation(name="scope_guard", as_type="guardrail", input=message[:500])
            except Exception:
                obs = _langfuse.start_observation(name="scope_guard", as_type="span", input=message[:500])
            obs.update(output={"decision": d.label, "layer": d.layer, "reason": d.reason})
            obs.score_trace(name="in_scope", value=1.0 if d.in_scope else 0.0,
                            comment=f"{d.layer}: {d.reason}"[:300])
            obs.end()
    except Exception as e:
        print(f"[lf-err] scope: {e}")


@app.on_event("startup")
async def _warm_scope_classifier() -> None:
    """Open the classifier's model connection at boot so the first user's
    follow-up isn't judged by the fail-closed fallback after a cold timeout."""
    async def _warm():
        try:
            llm = LLMClient(None, None)
            if llm.provider != "mock":
                await scope_decide("warm-up: tell me something", "_warmup", llm)
        except Exception as e:
            print(f"[scope] warm-up skipped: {e}")
    asyncio.create_task(_warm())


async def scope_decide(user_input: str, thread_id: str, llm: Any) -> "_scope.Decision":
    """Layered, fail-closed guard (agent/scope.py) in front of every turn."""
    quick = _scope.quick_check(user_input)
    if quick is not None:
        return quick
    if llm.provider == "mock":  # no real model behind it: nothing to misuse
        return _scope.Decision(True, "rule", "mock provider")
    key = f"{llm.provider}/{llm.model}"
    if key not in _SCOPE_CHATS:
        _SCOPE_CHATS[key] = _fast_chat_model(llm.provider, llm.model)
    return await _scope.classify(_SCOPE_CHATS[key], user_input, _scope_context(thread_id))


async def _scope_refusal(thread_id: str, user_input: str, decision: Optional["_scope.Decision"] = None):
    """Fixed refusal stream (same SSE contract, no agent run)."""
    trace_id = uuid.uuid4().hex[:12]
    thread_remember(thread_id, "user", user_input)
    thread_remember(thread_id, "assistant", TRAVEL_ONLY_NOTE)
    yield sse({"type": "agent_start", "agent": "TripPilot (scope-guard)",
               "trace_id": trace_id, "thread_id": thread_id,
               "llm_provider": "none", "llm_model": "scope-guard",
               "engine": "deepagents", "langfuse": False,
               **({"scope": {"layer": decision.layer, "reason": decision.reason}} if decision else {})})
    yield sse({"type": "text_delta", "content": TRAVEL_ONLY_NOTE, "trace_id": trace_id})
    yield sse({"type": "suggestions", "items": TRAVEL_ONLY_SUGGESTIONS, "trace_id": trace_id})
    yield sse({"type": "done", "trace_id": trace_id, "latency_ms": 1,
               "status": "complete"})


def _thread_budget_exceeded(thread_id: str) -> bool:
    """Lifetime token cap per chat. Totals survive restarts via the transcript's usage meta."""
    if _budgets.thread_tokens(thread_id) == 0:
        try:
            from tools import db as _db
            total = 0
            for m in _db.list_messages(thread_id, limit=1000):
                u = (m.get("meta") or {}).get("usage") or {}
                total += int(u.get("input_tokens", 0) or 0) + int(u.get("output_tokens", 0) or 0)
            _budgets.seed_thread(thread_id, total)
        except Exception as e:
            print(f"[budget] seed failed: {e}")
    return _budgets.thread_over_limit(thread_id)


async def stream_agent_events(user_input: str, thread_id: str,
                              provider: Optional[str] = None, model: Optional[str] = None,
                              files: Optional[List[str]] = None):
    """Dispatcher: mock (or missing framework) → legacy loop; else Deep Agents."""
    llm = LLMClient(provider, model)
    cmd = _cmds.parse(user_input or "")
    if cmd is not None:
        async for e in _command_stream(cmd[0], cmd[1], thread_id, llm):
            yield e
        return
    invoked = _skills.invocation(user_input or "", _skills.load_catalog()[0])
    if invoked:
        user_input = invoked
    hooked = await asyncio.to_thread(_hooks.run, "UserPromptSubmit", {"session_id": thread_id, "prompt": user_input})
    if hooked.block or hooked.stop:
        why = hooked.reason or hooked.stop_reason or "blocked by a policy hook"
        yield sse({"type": "agent_start", "agent": "TripPilot (hook)", "trace_id": "", "thread_id": thread_id,
                   "llm_provider": "none", "llm_model": "hook"})
        yield sse({"type": "text_delta", "content": f"I can't take that request: {why}"})
        yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "blocked"})
        return
    if hooked.context:
        user_input = f"{user_input}\n\n[Context added by a policy hook]\n{hooked.context}"
    if llm.provider != "mock":
        caps = _models.capabilities(llm.provider, llm.model)
        problem = ("can't call tools, so it can't run TripPilot" if not caps.get("tool_calling") else
                   "hasn't passed TripPilot's eval suite yet" if os.getenv("PAM_REQUIRE_CERTIFIED") == "1"
                   and not _models.is_certified(llm.provider, llm.model) else "")
        if problem:
            yield sse({"type": "agent_start", "agent": "TripPilot", "trace_id": "", "thread_id": thread_id,
                       "llm_provider": llm.provider, "llm_model": llm.model})
            yield sse({"type": "text_delta", "content": f"{llm.provider}/{llm.model} {problem}. "
                                                         "Pick another model from the menu."})
            yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"})
            return
        if thread_id in _NEEDS_COMPACT:
            _NEEDS_COMPACT.discard(thread_id)
            await compact_thread(thread_id, llm)
            yield _notice("compacted", "This chat was getting close to the model's limit, so I summarized "
                                       "the earlier messages first.")
    # The agent asked a question (ask_user): this message is the answer. Resume the
    # paused run instead of starting a new one (no scope check: the agent asked).
    question = await pending_question(thread_id, llm)
    if question is not None:
        thread_remember(thread_id, "user", user_input)
        agent = await _agent_for(thread_id, llm.provider, llm.model)
        async for e in run_deep_resumed(agent, llm, thread_id, [], resume={"answer": user_input}):
            yield e
        return
    decision = await scope_decide(user_input or "", thread_id, llm)
    _record_scope(thread_id, user_input or "", decision)
    if not decision.in_scope:
        async for e in _scope_refusal(thread_id, user_input or "", decision):
            yield e
        return
    if _thread_budget_exceeded(thread_id):
        b = _budgets.RunBudget()
        b.stop("thread_tokens")
        yield sse({"type": "agent_start", "agent": "TripPilot", "trace_id": "", "thread_id": thread_id,
                   "llm_provider": llm.provider, "llm_model": llm.model})
        yield sse({"type": "notice", "kind": "budget", "limit": "thread_tokens", "message": b.notice()})
        yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "budget_exceeded"})
        return
    if llm.provider == "mock" or not _DEEP_OK:
        async for e in stream_legacy_events(user_input, thread_id, provider, model, files):
            yield e
        return
    try:
        agent = await _agent_for(thread_id, llm.provider, llm.model)
    except Exception as e:
        print(f"[deep] build failed ({llm.provider}/{llm.model}), legacy fallback: {e}")
        async for e2 in stream_legacy_events(user_input, thread_id, provider, model, files):
            yield e2
        return
    async for e in _run_with_recovery(agent, llm, user_input, thread_id, files):
        yield e


def _thread_usage(thread_id: str) -> tuple:
    """(summed usage, answers counted) from the transcript's per-turn usage meta."""
    tot = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "tool_calls": 0}
    turns = 0
    try:
        from tools import db as _db
        for m in _db.list_messages(thread_id, limit=1000):
            u = (m.get("meta") or {}).get("usage") or {}
            if u:
                turns += 1
                for k in tot:
                    tot[k] += u.get(k, 0) or 0
    except Exception as e:
        print(f"[cost] {e}")
    return tot, turns


async def _command_stream(cmd: str, args: str, thread_id: str, llm: Any):
    """Built-in slash commands: answered without an agent run (compact uses the fast model)."""
    trace_id = uuid.uuid4().hex[:12]
    yield sse({"type": "agent_start", "agent": f"TripPilot /{cmd}", "trace_id": trace_id,
               "thread_id": thread_id, "llm_provider": "none", "llm_model": "command"})
    extra: List[Dict[str, Any]] = []  # events after the text (download cards, model switch)
    skills = load_skills()
    if cmd == "help":
        text = _cmds.help_text(skills)
    elif cmd == "skills":
        text = _cmds.skills_text(skills, skill_problems())
    elif cmd == "cost":
        from tools import db as _db
        usage, turns = _thread_usage(thread_id)
        totals = _cmds.rollup(_db.usage_rows(), _now_iso())
        text = _cmds.cost_text(usage, turns, _budgets.thread_limit(), totals)
    elif cmd == "model":
        want = args.strip()
        known = [f"{p['id']}/{m['id']}" for p in PROVIDERS if p["id"] != "mock" for m in p.get("models", [])]
        if want:
            prov, _, mod = want.partition("/")
            if want not in known and not (prov in {p["id"] for p in PROVIDERS} and mod):
                text = f"Unknown model `{want}`.\n\n"
            else:
                try:
                    build_chat_model(prov, mod)
                    extra.append({"type": "model_switch", "provider": prov, "model": mod})
                    llm = LLMClient(prov, mod)
                    text = f"Switched this chat to **{want}**.\n\n"
                except Exception as e:
                    text = f"Can't use `{want}`: {str(e)[:150]}\n\n"
        else:
            text = ""
        dp, dm = _settings.default_model()
        text += _cmds.model_text(f"{llm.provider}/{llm.model}", f"{dp}/{dm}",
                                 [f"{a}/{b}" for a, b in _fallback_chain()],
                                 dict(_settings.get("modelRoles") or {}), known)
    elif cmd == "doctor":
        text = _cmds.doctor_text(await admin_doctor())
    elif cmd == "export":
        fmt = "json" if args.strip().lower() == "json" else "md"
        extra.append({"type": "artifact", "kind": "md" if fmt == "md" else "json",
                      "url": f"/api/threads/{thread_id}/export?format={fmt}", "name": f"Chat {thread_id}.{fmt}"})
        url = f"/api/threads/{thread_id}/export?format={fmt}"
        text = (f"[Download this chat]({url}) as {'Markdown' if fmt == 'md' else 'JSON (the full transcript)'}. "
                "It's also in Downloads in the trip panel.")
    elif cmd == "style":
        want = args.strip()
        msg = ""
        if want:
            if _styles.instruction(want) is None:
                msg = f"No style called `{want}`.\n\n"
            else:
                ok, res = _settings.set_key("outputStyle", json.dumps(want), local=True)
                msg = "Saved for new chats. " if ok else f"{res}\n\n"
                if ok:
                    _rebuild_agents()
        text = msg + _cmds.style_text(_settings.live().get("outputStyle", "default"), _styles.available())
    elif cmd == "mode":
        err = _set_mode(thread_id, args) if args.strip() else None
        text = _cmds.mode_text(_thread_mode(thread_id), _settings.current().autonomous_allowed())
        if err:
            text = f"{err}\n\n{text}"
    elif cmd == "refresh":
        r = await refresh_snapshot(thread_id)
        text = _cmds.refresh_text(r["old"], r["new"], r["changes"])
    elif cmd == "memory":
        text = _cmds.memory_text(_memory.store().list())
    elif cmd == "remember":
        r = _memory.store().add(args, source="user")
        text = {"added": f"Remembered: {r['fact']['text'] if r['fact'] else ''}",
                "updated": f"Updated what I remember: {r['fact']['text'] if r['fact'] else ''}",
                "duplicate": "I already remember that.",
                "empty": "Tell me what to remember, e.g. `/remember I'm vegetarian`."}[r["status"]]
    elif cmd == "forget":
        if args.strip().lower() == "everything":
            text = f"Forgot everything ({_memory.store().purge()} facts)."
        else:
            gone = _memory.store().forget(args)
            text = ("Forgot: " + "; ".join(f["text"] for f in gone)) if gone else \
                "Nothing matched. `/memory` lists what I remember (with ids)."
    elif cmd == "mcp":
        if args.strip().lower() == "reload":
            await _mcp_client_tools(reload=True)
            _AGENT_CACHE.clear()
        text = _cmds.mcp_text(await mcp_status())
    elif cmd == "background":
        if not args.strip():
            text = "Tell me what to do, e.g. `/background Find monsoon getaways near Pune for July`."
        else:
            r = start_background(args, provider=llm.provider if llm.provider != "mock" else None,
                                 model=llm.model if llm.provider != "mock" else None)
            text = (f"Started in the background (run `{r['id']}`). I'll notify you when it's done; "
                    "you can close this tab. `/runs` shows progress.")
    elif cmd == "runs":
        from tools import db as _db
        text = _cmds.runs_text(_db.list_runs(10))
    elif cmd == "schedule":
        try:
            cron, what = _runs.parse_schedule_command(args)
            s = create_schedule(cron, what)
            text = (f"Scheduled `{s['id']}`: {_runs.describe(cron)}, “{what}”. "
                    f"Next run: {s['next_run'][:16].replace('T', ' ')}. `/unschedule {s['id']}` stops it.")
        except ValueError as e:
            text = f"Couldn't schedule that: {e}"
    elif cmd == "schedules":
        from tools import db as _db
        text = _cmds.schedules_text([{**s, "when": _runs.describe(s["cron"])} for s in _db.list_schedules()])
    elif cmd == "unschedule":
        from tools import db as _db
        text = "Stopped that schedule." if _db.delete_schedule(args.strip()) else \
            "No schedule with that id. `/schedules` lists them."
    elif cmd == "hooks":
        text = _cmds.hooks_text(_hooks.config().describe())
    elif cmd == "permissions":
        cleared = None
        if args.strip().lower() == "reset":
            cleared = _perms.clear_always_allow()
            _AGENT_CACHE.clear()
        text = _cmds.permissions_text(_perms.policy().describe(), cleared)
    elif cmd == "compact":
        summary = await compact_thread(thread_id, llm, focus=args)
        text = f"Compacted. I'll continue this chat from this summary:\n\n{summary}"
    else:  # clear
        from tools import db as _db
        _db.set_thread_checkpoint(thread_id, f"{thread_id}~c{uuid.uuid4().hex[:8]}", "")
        text = "Cleared. I won't use the earlier messages in this chat (they're still in your history)."
    yield sse({"type": "text_delta", "content": text, "trace_id": trace_id})
    for ev in extra:
        yield sse({**ev, "trace_id": trace_id})
    yield sse({"type": "done", "trace_id": trace_id, "latency_ms": 1, "status": "complete"})


async def _resume_plan(agent, llm, thread_id: str, d: "PlanDecision"):
    """Answer exit_plan_mode. Approve/edit: leave plan mode and carry the plan out in
    the same turn with the normal agent. Reject: the plan agent revises."""
    from tools import db as _db
    pending = [iv for iv in await _pending_interrupts(
        agent, {"configurable": {"thread_id": _cp_thread(thread_id)}}) if iv.get("kind") == "plan"]
    stored = _db.pending_plan(thread_id)
    if not pending and not stored:
        yield sse({"type": "tool_call_error", "tool": "agent", "error": "This chat isn't waiting for a plan approval."})
        yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"})
        return
    kind = d.type if d.type in ("approve", "edit", "reject") else "approve"
    plan = (d.plan.strip() if kind == "edit" and d.plan.strip()
            else pending[0]["plan"] if pending else stored)
    _db.set_pending_plan(thread_id, "")
    rec = TurnRecorder.continue_turn(thread_id, [f"plan_{kind}"])
    try:
        frame = sse({"type": "plan_decision", "decision": kind, "plan": plan})
        rec.feed(frame)
        yield frame
        if kind == "reject":
            if pending:
                revise = run_deep_resumed(agent, llm, thread_id, [],
                                          resume={"type": "reject", "message": d.message})
            else:  # plan came from a finished run: ask the plan agent for a new one
                why = d.message.strip() or "please rework it"
                revise = run_deep(agent, llm, f"Revise the plan: {why}", thread_id, continuing=True)
            async for e in revise:
                rec.feed(e)
                yield e
            return
        if pending:  # close the plan graph's pending tool call quietly, then run the normal agent
            async for e in run_deep_resumed(agent, llm, thread_id, [], resume={"type": "approve"}):
                if json.loads(e[6:]).get("type") in ("done", "suggestions", "text_delta"):
                    continue
                rec.feed(e)
                yield e
        _db.set_thread_mode(thread_id, None)
        frame = _notice("plan", "Plan approved. Plan mode is off for this chat; carrying it out now.")
        rec.feed(frame)
        yield frame
        normal = await _agent_for(thread_id, llm.provider, llm.model)
        async for e in run_deep(normal, llm, _plan.execute_prompt(plan), thread_id, continuing=True):
            rec.feed(e)
            yield e
    finally:
        rec.flush(interrupted=True)


_NEEDS_COMPACT: set = set()  # chats whose last prompt passed ~80% of the model's window


def _notice(kind: str, message: str) -> str:
    return sse({"type": "notice", "kind": kind, "message": message})


async def _run_with_recovery(agent, llm, user_input: str, thread_id: str,
                             files: Optional[List[str]] = None):
    """run_deep plus recovery when a run produced nothing:
    retryable provider error → backoff (honours retry-after) up to PAM_PROVIDER_RETRIES,
    then each backup model in settings' fallbackModels order; context overflow → compact
    the chat, retry once."""
    retries = int(os.getenv("PAM_PROVIDER_RETRIES", "2"))
    attempt, compacted = 0, False
    tried = {(llm.provider, llm.model)}
    while True:
        llm._provider_failed = llm._context_overflow = False
        llm._provider_error = None
        async for e in run_deep(agent, llm, user_input, thread_id, files):
            yield e
        err = getattr(llm, "_provider_error", None)
        if llm._context_overflow and not compacted:
            compacted = True
            yield _notice("compacted", "This chat got too long for the model, so I summarized the "
                                       "earlier messages and tried again.")
            await compact_thread(thread_id, llm)
            continue
        if not (llm._provider_failed or llm._context_overflow):
            return
        hint = _rel.retry_after(err) if err is not None else None
        worth_waiting = hint is None or hint <= _rel.MAX_RETRY_WAIT  # "retry in 73 min" = go to fallback
        if err is not None and _rel.is_retryable(err) and attempt < retries and worth_waiting:
            delay = _rel.backoff_delay(attempt, hint)
            attempt += 1
            yield _notice("retry", f"{llm.model} is busy. Retrying in {delay:.0f}s "
                                   f"(attempt {attempt} of {retries}).")
            await asyncio.sleep(delay)
            continue
        moved = False
        for fb in _fallback_chain():
            if fb in tried:
                continue
            tried.add(fb)
            print(f"[deep] retrying on fallback {fb[0]}/{fb[1]}")
            try:
                agent = await build_trip_agent_cached(fb[0], fb[1], _thread_mode(thread_id), _snap.active.get())
            except Exception as e:
                print(f"[deep] fallback {fb[0]}/{fb[1]} build failed: {e}")
                continue
            attempt = retries  # no backoff retries on a fallback: move down the chain instead
            failed_model = llm.model
            llm = LLMClient(fb[0], fb[1])
            yield _notice("fallback", f"Switching to {fb[1]} because {failed_model} is unavailable.")
            moved = True
            break
        if moved:
            continue
        msg = (f"The model provider isn't answering right now ({str(err)[:120]}). "
               "Try again in a minute, or pick another model from the menu.")
        yield sse({"type": "text_delta", "content": msg})
        yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"})
        return


def _cp_thread(thread_id: str) -> str:
    """Checkpointer thread for a chat (differs from the chat id once it was compacted)."""
    try:
        from tools import db as _db
        return _db.thread_checkpoint(thread_id)[0]
    except Exception:
        return thread_id


def _thread_summary(thread_id: str) -> str:
    try:
        from tools import db as _db
        return _db.thread_checkpoint(thread_id)[1]
    except Exception:
        return ""


_COMPACT_SYSTEM = ("Summarize this travel-planning chat so the conversation can continue without it. "
                   "Keep: destination(s), dates, number of people, budget, preferences, decisions made, "
                   "saved trip ids, bookings/emails/reminders done or pending, and open questions. "
                   "Bullet points, max 200 words. No preamble.")


async def compact_thread(thread_id: str, llm: Any, focus: str = "") -> str:
    """Summarize the chat and move it to a fresh checkpointer thread seeded with the summary.
    The original checkpoints and transcript are kept for audit."""
    pre = await asyncio.to_thread(_hooks.run, "PreCompact", {"session_id": thread_id, "custom_instructions": focus})
    if pre.context:  # hooks can say what the summary must keep
        focus = f"{focus}. {pre.context}".strip(". ")
    from tools import db as _db
    msgs = [m for m in _db.list_messages(thread_id, limit=200) if (m.get("content") or "").strip()]
    lines = [f"{m['role']}: {str(m['content'])[:800]}" for m in msgs[-40:]]
    prev = _thread_summary(thread_id)
    if prev:
        lines.insert(0, f"(earlier summary) {prev}")
    summary = ""
    if lines and getattr(llm, "provider", "mock") != "mock":
        try:
            chat = _fast_chat_model(llm.provider, llm.model)
            sys_msg = _COMPACT_SYSTEM + (f" Focus especially on: {focus}." if focus else "")
            out = await asyncio.wait_for(chat.ainvoke([("system", sys_msg), ("user", "\n".join(lines))]),
                                         timeout=25)
            summary, _ = _split_thoughts(getattr(out, "content", out))
        except Exception as e:
            print(f"[compact] summary model failed, using excerpt: {e}")
    if not summary.strip():  # deterministic fallback: the last few exchanges, trimmed
        summary = "\n".join(f"- {ln[:300]}" for ln in lines[-8:]) or "- (no earlier messages)"
    summary = summary.strip()[:2500]
    _db.set_thread_checkpoint(thread_id, f"{thread_id}~c{uuid.uuid4().hex[:8]}", summary)
    return summary

# ------------------------------------------------------- transcript recorder
# Everything the UI renders for a turn is the SSE stream, so we persist exactly
# that: the answer text plus the activity events (tool calls/results, sources,
# sub-agents, approvals, model, trace). The UI replays the events through the
# same reducer on reload, so old turns show their full activity like live ones.
_RECORD_SKIP = {"text_delta", "suggestions"}


class TurnRecorder:
    def __init__(self, thread_id: str):
        self.tid = thread_id
        self.mid: Optional[int] = None
        self.text = ""
        self.events: List[Dict[str, Any]] = []
        self.meta: Dict[str, Any] = {"status": "running"}

    @classmethod
    def new_turn(cls, thread_id: str, user_text: str, files: Optional[List[str]] = None):
        rec = cls(thread_id)
        try:
            from tools import db as _db
            _db.add_message(thread_id, "user", user_text,
                            meta={"files": [{"id": f} for f in (files or [])]})
            rec.mid = _db.add_message(thread_id, "assistant", "", [], rec.meta)
            _db.upsert_thread(thread_id, thread_title_for(user_text))
        except Exception as e:
            print(f"[transcript] start failed: {e}")
        return rec

    @classmethod
    def continue_turn(cls, thread_id: str, decisions: List[str]):
        """Resume after approval: keep extending the paused assistant turn."""
        rec = cls(thread_id)
        try:
            from tools import db as _db
            last = _db.last_message(thread_id, "assistant")
            if last:
                rec.mid, rec.text = last["id"], last.get("content") or ""
                rec.events, rec.meta = last.get("events") or [], last.get("meta") or {}
            else:
                rec.mid = _db.add_message(thread_id, "assistant", "", [], rec.meta)
        except Exception as e:
            print(f"[transcript] resume failed: {e}")
        rec.events.append({"type": "approval_decision", "decisions": decisions})
        rec.resumed_text = False
        return rec

    def feed(self, frame: str):
        if not frame.startswith("data: "):
            return
        try:
            ev = json.loads(frame[6:])
        except Exception:
            return
        t = ev.get("type")
        if t == "text_delta":
            if getattr(self, "resumed_text", True) is False:
                self.text, self.resumed_text = "", True  # resumed answer replaces the paused one (as in the UI)
            self.text += str(ev.get("content") or "")
            return
        if t == "suggestions":
            self.meta["suggestions"] = [str(x) for x in (ev.get("items") or [])][:3]
            self.flush()  # arrives after done
            return
        if t in _RECORD_SKIP:
            return
        last = self.events[-1] if self.events else None
        if t == "thinking_delta" and last and last.get("type") == "thinking_delta" \
                and last.get("parent_id") == ev.get("parent_id"):
            last["content"] = str(last.get("content") or "") + str(ev.get("content") or "")
            return
        self.events.append(ev)
        if t == "agent_start":
            self.meta["model"] = f"{ev.get('llm_provider', '')}/{ev.get('llm_model', '')}"
        if t == "done":
            self.meta.update({k: ev[k] for k in ("status", "trace_id", "langfuse_url", "usage") if ev.get(k)})
            self.meta.setdefault("status", "complete")
            if self.meta.get("status") == "running":
                self.meta["status"] = "complete"
        if t in ("done", "approval_required"):
            self.flush()

    def flush(self, interrupted: bool = False):
        if self.mid is None:
            return
        if interrupted and self.meta.get("status") == "running":
            self.meta["status"] = "interrupted"
        try:
            from tools import db as _db
            _db.update_message(self.mid, self.text, self.events, self.meta)
        except Exception as e:
            print(f"[transcript] save failed: {e}")


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    # Semaphore acquired INSIDE the generator: no leak if the client
    # disconnects before streaming starts, always released in finally.
    async def gen():
        from tools import actions as _actions
        _actions.ensure_reminder_loop()
        busy = await _acquire_run_slot(req.thread_id)
        if busy:
            yield sse({"type": "tool_call_error", "tool": "agent", "error": busy})
            yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "busy"})
            return
        rec = None
        try:
            # Mask cards/Aadhaar/PAN/PINs/keys before the agent, transcript or traces see them.
            message, pii = (_guard.mask_input(req.message) if _settings.get("guardrails.maskInput", True)
                            else (req.message, []))
            try:
                from tools import db as _db
                first_turn = not _db.list_messages(req.thread_id, limit=1)
            except Exception:
                first_turn = False
            rec = TurnRecorder.new_turn(req.thread_id, message, req.files)
            if first_turn:
                started = await asyncio.to_thread(_hooks.run, "SessionStart",
                                                  {"session_id": req.thread_id, "source": "startup"})
                if started.context:
                    message = f"{message}\n\n[Session context from a hook]\n{started.context}"
            if pii:
                notice = sse({"type": "guardrail", "kind": "pii_masked", "items": pii,
                              "message": _guard.pii_notice(pii), "masked_message": message})
                rec.feed(notice)
                yield notice
            async for e in stream_agent_events(message, req.thread_id,
                                              req.provider, req.model, req.files):
                rec.feed(e)
                yield e
            left = _mw.STEER.drop(req.thread_id)
            if left:  # the run ended before its next model call: the client sends these normally
                yield sse({"type": "steer_returned", "texts": left})
        except asyncio.CancelledError:
            print(f"[chat] client disconnected, run abandoned: {req.thread_id}")
            raise
        finally:
            if rec is not None:
                rec.flush(interrupted=True)
            _release_run_slot(req.thread_id)
    return _demo.sse_response(gen())

class SteerRequest(BaseModel):
    thread_id: str
    text: str


@app.post("/api/chat/steer")
def chat_steer(req: SteerRequest):
    """Add a message to the run going on in this chat (picked up before its next model call)."""
    from fastapi.responses import JSONResponse
    lock = _THREAD_LOCKS.get(req.thread_id)
    text = (req.text or "").strip()
    if not text:
        return JSONResponse({"ok": False, "error": "Empty message."}, status_code=400)
    if lock is None or not lock.locked():
        return JSONResponse({"ok": False, "error": "Nothing is running in this chat; send it normally."},
                            status_code=409)
    if _settings.get("guardrails.maskInput", True):
        text = _guard.mask_input(text)[0]
    _mw.STEER.add(req.thread_id, text)
    return {"ok": True, "pending": len(_mw.STEER.pending(req.thread_id))}


class ResumeDecision(BaseModel):
    type: str = "approve"  # approve | edit | reject
    edited_action: Optional[Dict[str, Any]] = None  # {name, args} for edit
    message: str = ""      # reason for reject
    always: bool = False   # approve + remember: stop asking for this tool (permissions.local.json)

class PlanDecision(BaseModel):
    type: str = "approve"   # approve | edit | reject
    plan: str = ""          # edited plan text (edit)
    message: str = ""       # reason (reject)


class ResumeRequest(BaseModel):
    thread_id: str = "default_thread"
    provider: Optional[str] = None
    model: Optional[str] = None
    decisions: List[ResumeDecision] = []
    plan: Optional[PlanDecision] = None  # answer to exit_plan_mode

@app.post("/api/chat/resume")
async def chat_resume(req: ResumeRequest):
    """Continue a paused run after human approval decisions."""
    async def gen():
        busy = await _acquire_run_slot(req.thread_id)
        if busy:
            yield sse({"type": "tool_call_error", "tool": "agent", "error": busy})
            yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "busy"})
            return
        try:
            cmds = []
            for d in req.decisions:
                if d.type == "edit" and isinstance(d.edited_action, dict):
                    cmds.append({"type": "edit", "edited_action": {
                        "name": d.edited_action.get("name", ""),
                        "args": d.edited_action.get("args", {}) or {}}})
                elif d.type == "reject":
                    cmds.append({"type": "reject", "message": d.message or ""})
                else:
                    cmds.append({"type": "approve"})
            llm = LLMClient(req.provider, req.model)
            if llm.provider == "mock" or not _DEEP_OK:
                yield sse({"type": "tool_call_error", "tool": "agent",
                           "error": "resume needs the deep agent (mock has no approvals)"})
                yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"})
                return
            try:
                agent = await _agent_for(req.thread_id, llm.provider, llm.model)
            except Exception as e:
                yield sse({"type": "tool_call_error", "tool": "agent", "error": f"rebuild failed: {e}"})
                yield sse({"type": "done", "trace_id": "", "latency_ms": 0, "status": "error"})
                return
            if req.plan is not None:
                async for e in _resume_plan(agent, llm, req.thread_id, req.plan):
                    yield e
                return
            # score human decisions (Langfuse human_approval: approve 1 / edit .5 / reject 0)
            try:
                if _langfuse is not None:
                    vals = {"approve": 1.0, "edit": 0.5, "reject": 0.0}
                    for d in req.decisions:
                        _langfuse.create_score(name="human_approval",
                                               value=vals.get(d.type, 0.0),
                                               comment=f"{req.thread_id}:{d.type}")
                    _langfuse.flush()
            except Exception as e:
                print(f"[lf-err] approval score: {e}")
            rec = TurnRecorder.continue_turn(req.thread_id, [c["type"] for c in cmds])
            decided = sse({"type": "approval_decision", "decisions": [c["type"] for c in cmds]})
            yield decided
            granted = []
            if any(d.always and d.type == "approve" for d in req.decisions):
                pending = [iv for iv in await _pending_interrupts(
                    agent, {"configurable": {"thread_id": _cp_thread(req.thread_id)}}) if iv.get("kind") != "ask"]
                for d, iv in zip(req.decisions, pending):
                    if not (d.always and d.type == "approve"):
                        continue
                    err = _perms.always_allow(iv["tool"])
                    msg = err or (f"Got it: I won't ask before `{iv['tool']}` again. "
                                  "Undo with /permissions reset.")
                    if not err:
                        granted.append(iv["tool"])
                    frame = sse({"type": "notice", "kind": "permissions", "message": msg})
                    rec.feed(frame)
                    yield frame
            try:
                async for e in run_deep_resumed(agent, llm, req.thread_id, cmds):
                    rec.feed(e)
                    yield e
            finally:
                rec.flush(interrupted=True)
                if granted:  # interrupt_on is baked into the graph: rebuild on next use
                    _AGENT_CACHE.clear()
        except asyncio.CancelledError:
            raise
        finally:
            _release_run_slot(req.thread_id)
    return _demo.sse_response(gen())

# ------------------------------------------------------- concurrency
_CHAT_SEM = asyncio.Semaphore(int(os.getenv("PAM_MAX_RUNS", "3")))  # free-tier guard
_MAX_RUNS = int(os.getenv("PAM_MAX_RUNS", "3"))
# One active run per thread. A second message to the same chat waits its turn
# (double-texting policy: enqueue) for up to PAM_THREAD_QUEUE_WAIT seconds.
_THREAD_LOCKS: Dict[str, asyncio.Lock] = {}
_THREAD_QUEUE_WAIT = float(os.getenv("PAM_THREAD_QUEUE_WAIT", "30"))


async def _acquire_run_slot(thread_id: str) -> Optional[str]:
    """Take the per-thread lock, then a global slot. Returns an error message when busy."""
    lock = _THREAD_LOCKS.setdefault(thread_id, asyncio.Lock())
    try:
        await asyncio.wait_for(lock.acquire(), timeout=_THREAD_QUEUE_WAIT)
    except asyncio.TimeoutError:
        return "This chat is still working on your previous message. Wait for it to finish or press Stop."
    try:
        await asyncio.wait_for(_CHAT_SEM.acquire(), timeout=5)
    except asyncio.TimeoutError:
        lock.release()
        return f"Busy: {_MAX_RUNS} chats are already running. Try again in a moment."
    return None


def _release_run_slot(thread_id: str) -> None:
    _CHAT_SEM.release()
    lock = _THREAD_LOCKS.get(thread_id)
    if lock is not None and lock.locked():
        lock.release()

if __name__ == "__main__":
    import uvicorn
    # fix accidental placeholder line above (kept for minimal diff safety)
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PAM_PORT", "8101")))
