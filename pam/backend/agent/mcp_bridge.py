"""MCP both ways (harness catalog: MCP transports, config, governance, "be an MCP server").

Server: TripPilot's tools as a remote MCP server (streamable HTTP) at /mcp/ on the
backend. Same token as the app (X-PAM-Token, or Authorization: Bearer <PAM_TOKEN>).
Read tools are always exposed; save/export tools too; email, reminder and booking
tools only with PAM_MCP_EXPOSE_ACTIONS=1. Results get the same untrusted-content
scrubbing and argument-level policy checks as inside TripPilot.

Client: mcp.json ("mcpServers", Claude Code's schema) lists remote servers whose
tools the agent can use, named mcp__<server>__<tool>:

    {"mcpServers": {"maps": {"type": "http", "url": "https://maps.example/mcp",
                             "headers": {"Authorization": "Bearer ${MAPS_TOKEN}"}}}}

${ENV} is expanded from the environment (secrets stay in .env). Only remote http /
streamable_http / sse servers load; stdio servers are refused (no tenant processes).
Governance: permissions.json rules apply (e.g. deny "mcp__maps__delete_*"); tools
without readOnlyHint ask for approval like other external actions; output is capped
(PAM_MCP_MAX_OUTPUT chars) and treated as untrusted; failing servers are skipped and
reported, and the circuit breaker covers each tool.
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REMOTE_TYPES = {"http": "streamable_http", "streamable_http": "streamable_http",
                "streamable-http": "streamable_http", "sse": "sse"}
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


# ------------------------------------------------------------------ server
def build_server(tools: Dict[str, Dict[str, Any]], risk_tiers: Dict[str, str], excluded: set):
    """FastMCP server exposing registered TripPilot tools. Mount its streamable_http_app()."""
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from .guardrails import sanitize_tool_result
    from .permissions import policy

    srv = FastMCP("TripPilot", instructions=(
        "Travel planning tools from TripPilot: weather for real dates, destination guides, nearby "
        "places, routes, currency and budget maths, and saved trips. Bookings are simulated."),
        stateless_http=True, json_response=True, streamable_http_path="/")
    expose_actions = os.getenv("PAM_MCP_EXPOSE_ACTIONS", "") == "1"
    for name, spec in tools.items():
        tier = risk_tiers.get(name, "read")
        if name in excluded or policy().decide(name) == "deny":
            continue
        if tier in ("external_send", "booking") and not expose_actions:
            continue
        fn = spec["fn"]

        @functools.wraps(fn)
        def call(*a, _fn=fn, _name=name, **k):
            bound = inspect.signature(_fn).bind_partial(*a, **k)
            blocked = policy().check_call(_name, dict(bound.arguments))
            if blocked:
                return {"error": blocked}
            res, _ = sanitize_tool_result(_name, _fn(*a, **k))
            return res

        srv.add_tool(call, name=name, description=(spec.get("description") or "").strip()[:1024],
                     annotations=ToolAnnotations(readOnlyHint=tier == "read",
                                                 destructiveHint=False,
                                                 openWorldHint=tier in ("read", "external_send", "booking")))
    return srv


# ------------------------------------------------------------------ client config
def default_path() -> Path:
    env = os.getenv("PAM_MCP_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "mcp.json"


def _expand(v: Any, missing: List[str]) -> Any:
    if isinstance(v, str):
        def sub(m):
            val = os.getenv(m.group(1))
            if val is None:
                missing.append(m.group(1))
                return ""
            return val
        return _ENV.sub(sub, v)
    if isinstance(v, dict):
        return {k: _expand(x, missing) for k, x in v.items()}
    if isinstance(v, list):
        return [_expand(x, missing) for x in v]
    return v


def parse_config(data: Any) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """{server: adapter connection}, problems."""
    conns, problems = {}, []
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}, ["expected {\"mcpServers\": {...}}"]
    for name, spec in servers.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", str(name)):
            problems.append(f"server name `{name}`: use letters, digits, - and _")
            continue
        if not isinstance(spec, dict):
            problems.append(f"{name}: must be an object")
            continue
        if spec.get("disabled"):
            continue
        kind = str(spec.get("type") or ("stdio" if spec.get("command") else "http")).lower()
        if kind == "stdio" or spec.get("command"):
            problems.append(f"{name}: stdio servers aren't loaded (no local processes on the server); "
                            "use a remote http server")
            continue
        if kind not in REMOTE_TYPES:
            problems.append(f"{name}: unknown type `{kind}`")
            continue
        missing: List[str] = []
        url = _expand(spec.get("url", ""), missing)
        headers = _expand(spec.get("headers") or {}, missing)
        if missing:
            problems.append(f"{name}: environment variable(s) not set: {', '.join(sorted(set(missing)))}")
            continue
        if not str(url).startswith(("http://", "https://")):
            problems.append(f"{name}: needs an http(s) `url`")
            continue
        conn: Dict[str, Any] = {"transport": REMOTE_TYPES[kind], "url": url}
        if headers:
            conn["headers"] = headers
        conns[name] = conn
    return conns, problems


def load_config(path: Optional[Path] = None) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    p = Path(path) if path else default_path()
    if not p.exists():
        return {}, []
    try:
        return parse_config(json.loads(p.read_text()))
    except Exception as e:
        return {}, [f"{p.name} could not be read ({e})"]


# ------------------------------------------------------------------ client tools
def _cap(content: Any, limit: int) -> Any:
    if isinstance(content, str) and len(content) > limit:
        return content[:limit] + f"\n[output cut at {limit} characters]"
    if isinstance(content, list):
        return [_cap(c, limit) if isinstance(c, str) else
                ({**c, "text": _cap(c.get("text", ""), limit)} if isinstance(c, dict) and "text" in c else c)
                for c in content]
    return content


def _govern(tool, server: str, risk_tiers: Dict[str, str], untrusted: set):
    """Rename to mcp__server__tool, set its risk tier, wrap output (cap, untrusted, breaker)."""
    from .reliability import BREAKER, unavailable_message
    from .guardrails import sanitize_tool_result
    original = tool.name
    name = f"mcp__{server}__{original}"
    tool.name = name
    ann = (getattr(tool, "metadata", None) or {})
    read_only = bool(ann.get("readOnlyHint") or (ann.get("annotations") or {}).get("readOnlyHint"))
    risk_tiers[name] = "read" if read_only else "external_send"  # unknown side effects: ask
    untrusted.add(name)
    limit = int(os.getenv("PAM_MCP_MAX_OUTPUT", "8000") or 8000)
    coro = tool.coroutine

    async def governed(*a, **k):
        down = BREAKER.open_for(name)
        if down:
            return unavailable_message(name, down)
        try:
            out = await coro(*a, **k)
        except Exception:
            BREAKER.record(name, False)
            raise
        BREAKER.record(name, True)
        if isinstance(out, tuple) and len(out) == 2:  # (content, artifact)
            content, artifact = out
            content = sanitize_tool_result(name, _cap(content, limit))[0]
            return content, artifact
        return sanitize_tool_result(name, _cap(out, limit))[0]

    tool.coroutine = governed
    return tool


async def load_tools(risk_tiers: Dict[str, str], untrusted: set,
                     path: Optional[Path] = None) -> Tuple[List[Any], Dict[str, Any]]:
    """Connect to every configured server; returns (tools, status {server: "ok (n tools)" | error})."""
    conns, problems = load_config(path)
    status: Dict[str, Any] = {"problems": problems, "servers": {}}
    if not conns:
        return [], status
    from langchain_mcp_adapters.client import MultiServerMCPClient
    client = MultiServerMCPClient(conns)
    tools: List[Any] = []
    for server in conns:
        try:
            got = await client.get_tools(server_name=server)
        except Exception as e:  # health check: a down server is skipped, not fatal
            msg = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
            status["servers"][server] = f"unavailable: {msg}"
            print(f"[mcp] {server} unavailable: {msg}")
            continue
        tools += [_govern(t, server, risk_tiers, untrusted) for t in got]
        status["servers"][server] = f"ok ({len(got)} tools)"
    return tools, status
