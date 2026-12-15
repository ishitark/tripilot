"""Extensions as Markdown files: agents, tools, MCP servers, hooks and skills.

Every kind is one .md file: YAML frontmatter for the settings, the body for the prompt or
notes. `trippilot add <file|folder>` installs them and `trippilot export <kind> <name>`
writes them back out, so they can be shared as plain files (like Claude Code's .claude/).

The kind comes from `type:` in the frontmatter, else from the folder the file sits in
(agents/, tools/, mcp/, hooks/, skills/), else SKILL.md means a skill.

agent  (stored as agents/<name>.md; becomes a sub-agent the main agent can delegate to)
    ---
    type: agent
    name: visa-checker
    description: Checks visa and entry rules. Use for any trip abroad.
    tools: web_lookup, destination_guide      # optional; default: all read tools
    model: inherit                            # inherit | fast | strong | provider/model
    ---
    <system prompt>

tool   (stored as http_tools/<name>.md; an HTTP API call, no code)
    ---
    type: tool
    name: country_facts
    description: Capital, currency and languages of a country.
    method: GET                               # GET | POST
    url: https://restcountries.com/v3.1/name/{country}?fields=capital,currencies
    params:
      country: {type: string, description: Country name, required: true}
    headers: {X-Api-Key: "${COUNTRY_API_KEY}"}  # optional; ${ENV} from .env
    risk: read                                # read | write | external_send | booking
    ---
    <optional notes, appended to the description>

mcp    (merged into mcp.json)       ---  type: mcp / name / url / transport / headers  ---
hook   (merged into hooks.json)     ---  type: hook / event / matcher / handler: prompt|http|function
                                         / url / function / timeout / fail_mode  ---
                                    body = the rubric for prompt hooks
skill  (skills/<name>/SKILL.md)     the Agent Skills format; `type: skill` optional
"""
from __future__ import annotations

import inspect
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

KINDS = ("agent", "tool", "mcp", "hook", "skill")
_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)
_AGENT_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}
BUILTIN_AGENTS = {"destination_researcher", "logistics_planner", "booking_agent", "general-purpose"}
BASE = Path(__file__).resolve().parent.parent


def agents_dir() -> Path:
    return Path(os.getenv("PAM_AGENTS_DIR") or BASE / "agents")


def http_tools_dir() -> Path:
    return Path(os.getenv("PAM_HTTP_TOOLS_DIR") or BASE / "http_tools")


# ------------------------------------------------------------------ parsing
def split(text: str) -> Tuple[Dict[str, Any], str]:
    m = _FRONT.match(text or "")
    if not m:
        raise ValueError("missing YAML frontmatter (a --- block at the top)")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"frontmatter is not valid YAML ({str(e).splitlines()[0]})")
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be key: value pairs")
    return meta, m.group(2).strip()


def detect_kind(meta: Dict[str, Any], filename: str = "") -> Optional[str]:
    k = str(meta.get("type", "")).strip().lower()
    if k in KINDS:
        return k
    parts = Path(filename).parts
    for folder, kind in (("agents", "agent"), ("tools", "tool"), ("http_tools", "tool"),
                         ("mcp", "mcp"), ("hooks", "hook"), ("skills", "skill")):
        if folder in parts[:-1]:
            return kind
    if Path(filename).name == "SKILL.md":
        return "skill"
    return None


def render(meta: Dict[str, Any], body: str) -> str:
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{front}\n---\n" + (f"\n{body.strip()}\n" if body.strip() else "")


def _list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x).strip() for x in v if str(x).strip()]


# ------------------------------------------------------------------ agents
def parse_agent(text: str, known_tools: Optional[set] = None) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    try:
        meta, body = split(text)
    except ValueError as e:
        return None, [str(e)]
    probs = []
    name, desc = str(meta.get("name", "")).strip(), str(meta.get("description", "")).strip()
    if not _AGENT_NAME.match(name) or len(name) > 64:
        probs.append("`name` must be lowercase letters, digits and hyphens")
    elif name in BUILTIN_AGENTS:
        probs.append(f"`{name}` is a built-in agent name")
    if not desc:
        probs.append("`description` is required (it tells the main agent when to delegate)")
    if len(body) < 20:
        probs.append("the body (the agent's system prompt) is empty or too short")
    tools = _list(meta.get("tools"))
    unknown = [t for t in tools if known_tools is not None and t not in known_tools]
    if unknown:
        probs.append(f"unknown tools: {', '.join(unknown)}")
    model = str(meta.get("model", "inherit") or "inherit").strip()
    if probs:
        return None, probs
    return {"name": name, "description": desc[:1024], "tools": tools, "model": model, "prompt": body}, []


def load_agents(known_tools: Optional[set] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    out, problems = [], []
    d = agents_dir()
    if not d.exists():
        return out, problems
    for f in sorted(d.glob("*.md")):
        a, probs = parse_agent(f.read_text(), known_tools)
        if a is None:
            problems += [f"agents/{f.name}: {p}" for p in probs]
        elif a["name"] != f.stem:
            problems.append(f"agents/{f.name}: `name` ({a['name']}) must match the file name")
        else:
            out.append(a)
    return out, problems


# ------------------------------------------------------------------ HTTP tools
def parse_tool(text: str, taken: Optional[set] = None) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    try:
        meta, body = split(text)
    except ValueError as e:
        return None, [str(e)]
    probs = []
    name, desc = str(meta.get("name", "")).strip(), str(meta.get("description", "")).strip()
    if not _TOOL_NAME.match(name):
        probs.append("`name` must be lowercase letters, digits and _ (3-41 chars, starting with a letter)")
    elif taken and name in taken:
        probs.append(f"`{name}` is already a tool")
    if len(desc) < 20:
        probs.append("`description` must say when to use the tool (at least 20 characters)")
    method = str(meta.get("method", "GET")).upper()
    if method not in ("GET", "POST"):
        probs.append("`method` must be GET or POST")
    url = str(meta.get("url", ""))
    if not url.startswith(("https://", "http://")):
        probs.append("`url` must be an http(s) URL")
    params = meta.get("params") or {}
    if not isinstance(params, dict):
        probs.append("`params` must map names to {type, description, required}")
        params = {}
    clean: Dict[str, Dict[str, Any]] = {}
    for p, spec in params.items():
        spec = spec if isinstance(spec, dict) else {"type": str(spec)}
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", str(p)):
            probs.append(f"param `{p}`: use lowercase letters, digits and _")
            continue
        typ = str(spec.get("type", "string"))
        if typ not in TYPES:
            probs.append(f"param `{p}`: type must be one of {', '.join(TYPES)}")
            continue
        clean[str(p)] = {"type": typ, "description": str(spec.get("description", "")),
                         "required": bool(spec.get("required", "default" not in spec)),
                         **({"default": spec["default"]} if "default" in spec else {})}
    for ph in re.findall(r"\{([a-z_][a-z0-9_]*)\}", url):
        if ph not in clean:
            probs.append(f"url uses {{{ph}}} but no param `{ph}` is declared")
    risk = str(meta.get("risk", "read"))
    if risk not in ("read", "write", "external_send", "booking"):
        probs.append("`risk` must be read, write, external_send or booking")
    headers = meta.get("headers") or {}
    if not isinstance(headers, dict):
        probs.append("`headers` must be name: value pairs")
        headers = {}
    if probs:
        return None, probs
    full_desc = desc + (f"\n\n{body}" if body else "")
    return {"name": name, "description": full_desc[:2000], "method": method, "url": url,
            "params": clean, "headers": {str(k): str(v) for k, v in headers.items()}, "risk": risk}, []


def make_http_tool(spec: Dict[str, Any]) -> Callable:
    """A plain Python function with a real signature, so it registers like any built-in tool."""
    import urllib.parse
    from toolbase import safe_get, safe_post

    params = spec["params"]

    def call(**kw):
        missing = [m for m in _ENV.findall(json.dumps(spec["headers"]) + spec["url"]) if os.getenv(m) is None]
        if missing:
            return {"error": f"{spec['name']} isn't configured: set {', '.join(missing)} in .env"}
        headers = {k: _ENV.sub(lambda m: os.getenv(m.group(1), ""), v) for k, v in spec["headers"].items()}
        url = _ENV.sub(lambda m: os.getenv(m.group(1), ""), spec["url"])
        rest = {}
        for p, v in kw.items():
            if v is None:
                continue
            if "{" + p + "}" in url:
                url = url.replace("{" + p + "}", urllib.parse.quote(str(v), safe=""))
            else:
                rest[p] = v
        try:
            if spec["method"] == "GET":
                if rest:
                    url += ("&" if "?" in url else "?") + urllib.parse.urlencode(rest)
                raw = safe_get(url, timeout=15, headers=headers or None)
            else:
                raw = safe_post(url, rest, headers={"Content-Type": "application/json", **headers}, timeout=15)
        except Exception as e:
            return {"error": f"{spec['name']} request failed: {str(e)[:200]}"}
        text = raw.decode("utf-8", "replace")
        try:
            data = json.loads(text)
        except ValueError:
            return {"text": text[:4000], "source": url.split("?")[0]}
        out = json.dumps(data, ensure_ascii=False)
        if len(out) > 6000:
            return {"result": out[:6000] + " …[cut]", "source": url.split("?")[0]}
        return {"result": data, "source": url.split("?")[0]} if not isinstance(data, dict) \
            else {**data, "source": url.split("?")[0]}

    sig_params, ann = [], {}
    required = [(p, s) for p, s in params.items() if s["required"]]
    optional = [(p, s) for p, s in params.items() if not s["required"]]
    for p, s in required + optional:
        typ = TYPES[s["type"]]
        default = inspect.Parameter.empty if s["required"] else s.get("default", None)
        sig_params.append(inspect.Parameter(p, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default,
                                            annotation=typ if s["required"] else Optional[typ]))
        ann[p] = typ if s["required"] else Optional[typ]
    ann["return"] = Dict[str, Any]

    def tool_fn(*a, **k):
        bound = tool_fn.__signature__.bind(*a, **k)
        bound.apply_defaults()
        return call(**bound.arguments)

    tool_fn.__name__ = spec["name"]
    tool_fn.__qualname__ = spec["name"]
    tool_fn.__doc__ = spec["description"]
    tool_fn.__signature__ = inspect.Signature(sig_params, return_annotation=Dict[str, Any])
    tool_fn.__annotations__ = ann
    return tool_fn


def load_http_tools(taken: set) -> Tuple[List[Dict[str, Any]], List[str]]:
    out, problems = [], []
    d = http_tools_dir()
    if not d.exists():
        return out, problems
    for f in sorted(d.glob("*.md")):
        spec, probs = parse_tool(f.read_text(), taken)
        if spec is None:
            problems += [f"http_tools/{f.name}: {p}" for p in probs]
        elif spec["name"] != f.stem:
            problems.append(f"http_tools/{f.name}: `name` ({spec['name']}) must match the file name")
        else:
            out.append(spec)
            taken = taken | {spec["name"]}
    return out, problems


# ------------------------------------------------------------------ conversions
def mcp_entry(meta: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    name = str(meta.get("name", "")).strip()
    spec = {"type": str(meta.get("transport") or meta.get("server_type") or "http"),
            "url": str(meta.get("url", "")), "headers": meta.get("headers") or {}}
    if meta.get("disabled"):
        spec["disabled"] = True
    return name, spec


def hook_entry(meta: Dict[str, Any], body: str) -> Tuple[str, str, Dict[str, Any]]:
    kind = str(meta.get("handler", "prompt")).lower()
    handler: Dict[str, Any] = {"type": {"url": "http", "webhook": "http"}.get(kind, kind),
                               "timeout": meta.get("timeout", 10),
                               "failMode": meta.get("fail_mode", meta.get("failMode", "open"))}
    if handler["type"] == "http":
        handler["url"] = str(meta.get("url", ""))
    elif handler["type"] == "function":
        handler["function"] = str(meta.get("function", ""))
    elif handler["type"] == "prompt":
        handler["prompt"] = str(meta.get("prompt") or body)
    return str(meta.get("event", "")), str(meta.get("matcher", "") or ""), handler
