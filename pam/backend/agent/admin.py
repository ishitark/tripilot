"""Add / remove extensions: skills, MCP servers, hooks and permission rules.

Used by the /api/admin/* endpoints, which back the CLI (`trippilot skills add …`,
`trippilot mcp add …`, `trippilot hooks add …`, `trippilot permissions allow …`).
Every change is validated with the same parser the agent uses before anything is
written; a change that would add a problem is refused and nothing is written.
Files are written atomically (temp file + rename). Callers reload caches afterwards.
Each function returns (ok, message, details).
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import hooks as _hooks
from . import mcp_bridge as _mcp
from . import permissions as _perms
from . import skills as _skills

Result = Tuple[bool, str, Dict[str, Any]]
MAX_SKILL_FILES = 30
MAX_SKILL_FILE_BYTES = 200_000
_SECRETISH = re.compile(r"^(bearer\s+)?[A-Za-z0-9_\-.]{24,}$", re.I)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def _read_json(path: Path, empty: Any) -> Any:
    if not path.exists():
        return json.loads(json.dumps(empty))
    return json.loads(path.read_text())


# ------------------------------------------------------------------ skills
def _safe_rel(rel: str) -> Optional[str]:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel.strip():
        return None
    return p.as_posix()


def add_skill(name: str, files: Dict[str, str], overwrite: bool = False,
              root: Optional[Path] = None) -> Result:
    """files: {relative path: text}; must include SKILL.md."""
    root = root or _skills.skills_dir()
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name or "") or len(name) > 64:
        return False, "Skill names are lowercase letters, digits and hyphens (max 64).", {}
    if "SKILL.md" not in files:
        return False, "A skill needs a SKILL.md file.", {}
    if len(files) > MAX_SKILL_FILES:
        return False, f"Too many files (max {MAX_SKILL_FILES}).", {}
    dest = root / name
    if dest.exists() and not overwrite:
        return False, f"Skill `{name}` already exists. Use --force to replace it.", {}
    with tempfile.TemporaryDirectory(dir=root.parent if root.parent.exists() else None) as tmp:
        stage = Path(tmp) / name
        for rel, text in files.items():
            safe = _safe_rel(rel)
            if safe is None:
                return False, f"Bad file path `{rel}`.", {}
            if len(text.encode()) > MAX_SKILL_FILE_BYTES:
                return False, f"`{rel}` is larger than {MAX_SKILL_FILE_BYTES // 1000} KB.", {}
            f = stage / safe
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        skill, problems = _skills.parse_skill(stage / "SKILL.md")
        if skill is None:
            return False, "SKILL.md isn't valid: " + "; ".join(p.split(": ", 1)[-1] for p in problems), {}
        root.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(stage), str(dest))
    return True, f"Added skill `{name}`.", {"skill": skill.summary(), "warnings": skill.warnings}


def remove_skill(name: str, root: Optional[Path] = None) -> Result:
    root = root or _skills.skills_dir()
    dest = root / name
    if not re.fullmatch(r"[a-z0-9-]+", name or "") or not (dest / "SKILL.md").exists():
        return False, f"No skill `{name}`.", {}
    shutil.rmtree(dest)
    return True, f"Removed skill `{name}`.", {}


def show_skill(name: str, root: Optional[Path] = None) -> Result:
    root = root or _skills.skills_dir()
    f = root / name / "SKILL.md"
    if not re.fullmatch(r"[a-z0-9-]+", name or "") or not f.exists():
        return False, f"No skill `{name}`.", {}
    skill, problems = _skills.parse_skill(f)
    return True, "", {"text": f.read_text(), "problems": problems,
                      "files": skill.files if skill else []}


# ------------------------------------------------------------------ MCP servers
def add_mcp_server(name: str, spec: Dict[str, Any], overwrite: bool = False,
                   path: Optional[Path] = None) -> Result:
    path = path or _mcp.default_path()
    data = _read_json(path, {"mcpServers": {}})
    servers = data.setdefault("mcpServers", {})
    if name in servers and not overwrite:
        return False, f"MCP server `{name}` already exists. Use --force to replace it.", {}
    spec = {k: v for k, v in spec.items() if v not in (None, "", {})}
    _, problems = _mcp.parse_config({"mcpServers": {name: spec}})
    if problems:
        return False, "; ".join(problems), {}
    warnings = [f"header `{k}` looks like a literal secret: prefer ${{ENV_VAR}} so it stays in .env"
                for k, v in (spec.get("headers") or {}).items()
                if isinstance(v, str) and "${" not in v and _SECRETISH.match(v.strip())]
    servers[name] = spec
    _write_json(path, data)
    return True, f"Added MCP server `{name}`.", {"warnings": warnings}


def remove_mcp_server(name: str, path: Optional[Path] = None) -> Result:
    path = path or _mcp.default_path()
    data = _read_json(path, {"mcpServers": {}})
    if name not in data.get("mcpServers", {}):
        return False, f"No MCP server `{name}`.", {}
    del data["mcpServers"][name]
    _write_json(path, data)
    return True, f"Removed MCP server `{name}`.", {}


def list_mcp_servers(path: Optional[Path] = None) -> Dict[str, Any]:
    path = path or _mcp.default_path()
    data = _read_json(path, {"mcpServers": {}})
    return {"servers": data.get("mcpServers", {}), "problems": _mcp.load_config(path)[1]}


# ------------------------------------------------------------------ hooks
def add_hook(event: str, handler: Dict[str, Any], matcher: str = "",
             path: Optional[Path] = None) -> Result:
    path = path or _hooks.default_path()
    data = _read_json(path, {"hooks": {}})
    groups = data.setdefault("hooks", {}).setdefault(event, [])
    handler = {k: v for k, v in handler.items() if v not in (None, "")}
    before = len(_hooks.parse_config(data, "x").problems)
    group = next((g for g in groups if isinstance(g, dict) and str(g.get("matcher", "")) == matcher), None)
    if group is not None:
        same = lambda h: {k: h.get(k) for k in ("type", "url", "function", "prompt")}  # noqa: E731
        for hi, h in enumerate(group.get("hooks", []) or []):
            if isinstance(h, dict) and same(h) == same(handler):
                gi = groups.index(group)
                return False, f"That hook already exists (id {event}.{gi}.{hi}).", {"id": f"{event}.{gi}.{hi}"}
    if group is None:
        group = {"matcher": matcher, "hooks": []} if matcher else {"hooks": []}
        groups.append(group)
    group.setdefault("hooks", []).append(handler)
    cfg = _hooks.parse_config(data, "x")
    if event not in _hooks.EVENTS:
        return False, f"Unknown event `{event}`. Events: {', '.join(_hooks.EVENTS)}.", {}
    if len(cfg.problems) > before:
        return False, "; ".join(cfg.problems[before:]) or "; ".join(cfg.problems), {}
    _write_json(path, data)
    added = next((h for h in reversed(cfg.handlers) if h.event == event), None)
    return True, f"Added {handler.get('type')} hook on {event}" + (f" for `{matcher}`" if matcher else "") + ".", \
        {"id": added.ref if added else ""}


def remove_hook(ref: str, path: Optional[Path] = None) -> Result:
    path = path or _hooks.default_path()
    if (ref or "").startswith("settings:"):
        return False, "That hook comes from settings.json; edit `hooks` there (`trippilot settings edit`).", {}
    m = re.fullmatch(r"([A-Za-z]+)\.(\d+)\.(\d+)", ref or "")
    if not m:
        return False, "Hook ids look like `PreToolUse.0.1` (see `trippilot hooks list`).", {}
    event, gi, hi = m.group(1), int(m.group(2)), int(m.group(3))
    data = _read_json(path, {"hooks": {}})
    try:
        group = data["hooks"][event][gi]
        del group["hooks"][hi]
    except (KeyError, IndexError, TypeError):
        return False, f"No hook `{ref}`.", {}
    if not group["hooks"]:
        del data["hooks"][event][gi]
    if not data["hooks"][event]:
        del data["hooks"][event]
    _write_json(path, data)
    return True, f"Removed hook `{ref}`. Ids after it in the same event may have changed.", {}


# ------------------------------------------------------------------ permissions
def change_rule(kind: str, rule: str, add: bool = True, path: Optional[Path] = None) -> Result:
    path = path or _perms.default_path()
    if kind not in ("allow", "ask", "deny", "locked"):
        return False, "Kind must be allow, ask, deny or locked.", {}
    data = _read_json(path, {"permissions": {"allow": [], "ask": [], "deny": []}, "locked": []})
    bucket = data.setdefault("locked", []) if kind == "locked" else \
        data.setdefault("permissions", {}).setdefault(kind, [])
    if add:
        if kind != "locked":
            parsed, err = _perms.parse_rule(rule)
            if err:
                return False, err, {}
        if rule in bucket:
            return False, f"`{rule}` is already in {kind}.", {}
        bucket.append(rule)
        pol = _perms.build_policy(data, path.name)
        if pol.problems:
            return False, "; ".join(pol.problems), {}
    else:
        if rule not in bucket:
            return False, f"`{rule}` isn't in {kind}.", {}
        bucket.remove(rule)
    _write_json(path, data)
    note = ""
    if add and kind == "allow" and _perms.RISK_TIERS.get(rule) in _perms.ALWAYS_ASK_TIERS:
        note = " This tool will no longer ask for approval."
    return True, (f"Added `{rule}` to {kind}." if add else f"Removed `{rule}` from {kind}.") + note, {}


# ------------------------------------------------------------------ doctor
def doctor() -> Dict[str, List[str]]:
    from . import runs as _runs
    return {"skills": _skills.load_catalog()[1], "hooks": _hooks.load_config().problems,
            "permissions": _perms.load_policy().problems, "mcp": _mcp.load_config()[1],
            "triggers": _runs.load_triggers()[1],
            "instructions": [] if _skills.instruction_sources() else ["no memory/AGENTS.md found"]}


# ------------------------------------------------------------------ system prompts + AGENTS.md
PROMPT_KEYS = {"main": "trip-planner-main", "researcher": "destination-researcher",
               "logistics": "logistics-planner", "booking": "booking-agent"}
MAX_PROMPT_CHARS = 40_000


def prompts_dir() -> Path:
    import os
    env = os.getenv("PAM_PROMPTS_DIR")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "prompts"


def prompt_override(key: str) -> Optional[str]:
    f = prompts_dir() / f"{key}.md"
    return f.read_text() if f.exists() else None


def save_prompt(key: str, text: str, langfuse: Any = None) -> Result:
    """Publish a new Langfuse version (label production) when a client is given,
    otherwise save a local override file (prompts/<key>.md, takes precedence)."""
    if key not in PROMPT_KEYS:
        return False, f"Unknown prompt `{key}`. Prompts: {', '.join(PROMPT_KEYS)}.", {}
    text = (text or "").strip()
    if len(text) < 40:
        return False, "That prompt is too short to be a real system prompt (min 40 characters).", {}
    if len(text) > MAX_PROMPT_CHARS:
        return False, f"Prompts are limited to {MAX_PROMPT_CHARS:,} characters.", {}
    if langfuse is not None:
        from .lf_prompts import PROMPT_DEFS
        name = PROMPT_KEYS[key]
        try:
            p = langfuse.create_prompt(name=name, prompt=text, type="text", labels=["production"],
                                       config=PROMPT_DEFS[name]["config"],
                                       commit_message="edited from the TripPilot CLI")
        except Exception as e:
            return False, f"Langfuse refused the new version: {str(e)[:200]}", {}
        if prompt_override(key) is not None:
            return True, f"Published `{name}` version {getattr(p, 'version', '?')} to Langfuse, but a local " \
                         f"override (prompts/{key}.md) still wins. Remove it with `trippilot prompt reset {key}`.", \
                {"where": "langfuse", "version": getattr(p, "version", None)}
        return True, f"Published `{name}` version {getattr(p, 'version', '?')} to Langfuse (label production).", \
            {"where": "langfuse", "version": getattr(p, "version", None)}
    d = prompts_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{key}.md.tmp"
    tmp.write_text(text + "\n")
    tmp.replace(d / f"{key}.md")
    return True, f"Saved a local override for `{key}` (prompts/{key}.md). It wins over Langfuse and the built-in copy.", \
        {"where": "local"}


def reset_prompt(key: str) -> Result:
    if key not in PROMPT_KEYS:
        return False, f"Unknown prompt `{key}`.", {}
    f = prompts_dir() / f"{key}.md"
    if not f.exists():
        return False, f"`{key}` has no local override.", {}
    f.unlink()
    return True, f"Removed the local override for `{key}`; it uses Langfuse or the built-in copy again.", {}


def instructions_path() -> Path:
    return _skills.MEMORY_DIR / "AGENTS.md" if not _instructions_env() else Path(_instructions_env())


def _instructions_env() -> str:
    import os
    return os.getenv("PAM_INSTRUCTIONS_FILE", "")


def read_instructions() -> str:
    p = instructions_path()
    if p.exists():
        return p.read_text()
    alias = p.with_name("CLAUDE.md")
    return alias.read_text() if alias.exists() else ""


def save_instructions(text: str) -> Result:
    text = (text or "").strip()
    if len(text) > 20_000:
        return False, "AGENTS.md is limited to 20,000 characters.", {}
    p = instructions_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".md.tmp")
    tmp.write_text(text + "\n" if text else "")
    tmp.replace(p)
    return True, "Saved AGENTS.md. Every chat uses it from its next message.", {}


# ------------------------------------------------------------------ tools
def tools_path() -> Path:
    import os
    env = os.getenv("PAM_TOOLS_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "tools.json"


def tool_overrides() -> Dict[str, Dict[str, Any]]:
    try:
        return _read_json(tools_path(), {"tools": {}}).get("tools", {})
    except Exception as e:
        print(f"[tools] tools.json ignored: {e}")
        return {}


def tool_description(name: str, default: str) -> str:
    """The model-facing description: tools.json override, else the tool's own."""
    o = tool_overrides().get(name, {})
    return str(o.get("description") or default)


def set_tool_description(name: str, text: str, known: set) -> Result:
    if name not in known:
        return False, f"No tool `{name}`. `trippilot tools list` shows them.", {}
    text = " ".join((text or "").split()) if "\n" not in (text or "") else (text or "").strip()
    if len(text) < 20:
        return False, "Descriptions tell the model when to use a tool; write at least 20 characters.", {}
    if len(text) > 2000:
        return False, "Descriptions are limited to 2,000 characters.", {}
    data = _read_json(tools_path(), {"tools": {}})
    data.setdefault("tools", {}).setdefault(name, {})["description"] = text
    _write_json(tools_path(), data)
    return True, f"Updated the description of `{name}`. New chats and messages use it right away.", {}


def reset_tool(name: str) -> Result:
    data = _read_json(tools_path(), {"tools": {}})
    if name not in data.get("tools", {}):
        return False, f"`{name}` has no override.", {}
    del data["tools"][name]
    _write_json(tools_path(), data)
    return True, f"`{name}` uses its built-in description again.", {}


# ------------------------------------------------------------------ Markdown install / export
def install_md(text: str, filename: str = "", kind: Optional[str] = None, overwrite: bool = False,
               known_tools: Optional[set] = None, taken_tools: Optional[set] = None,
               extra_files: Optional[Dict[str, str]] = None) -> Result:
    """Install one extension .md (agent, tool, mcp, hook or skill). See agent/md_ext.py for formats."""
    from . import md_ext
    try:
        meta, body = md_ext.split(text)
    except ValueError as e:
        return False, f"{filename or 'file'}: {e}", {}
    kind = kind or md_ext.detect_kind(meta, filename)
    if kind not in md_ext.KINDS:
        return False, (f"{filename or 'file'}: can't tell what this is. Add `type:` to the frontmatter "
                       f"({' | '.join(md_ext.KINDS)})."), {}
    name = str(meta.get("name", "")).strip()

    if kind == "agent":
        meta.pop("type", None)
        clean = md_ext.render(meta, body)
        a, probs = md_ext.parse_agent(clean, known_tools)
        if a is None:
            return False, "Agent not added: " + "; ".join(probs), {"kind": kind}
        dest = md_ext.agents_dir() / f"{a['name']}.md"
        if dest.exists() and not overwrite:
            return False, f"Agent `{a['name']}` already exists. Use --force to replace it.", {"kind": kind}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(clean)
        return True, f"Added agent `{a['name']}`. The main agent can now delegate to it.", \
            {"kind": kind, "name": a["name"]}

    if kind == "tool":
        meta.pop("type", None)
        clean = md_ext.render(meta, body)
        taken = set(taken_tools or set())
        dest = md_ext.http_tools_dir() / f"{name}.md"
        if dest.exists():
            if not overwrite:
                return False, f"Tool `{name}` already exists. Use --force to replace it.", {"kind": kind}
            taken.discard(name)
        spec, probs = md_ext.parse_tool(clean, taken)
        if spec is None:
            return False, "Tool not added: " + "; ".join(probs), {"kind": kind}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(clean)
        note = "" if spec["risk"] == "read" else " It asks for approval before each call."
        return True, f"Added HTTP tool `{name}` ({spec['method']} {spec['url'].split('?')[0]}).{note}", \
            {"kind": kind, "name": name}

    if kind == "mcp":
        n, spec = md_ext.mcp_entry(meta)
        ok, msg, extra = add_mcp_server(n, spec, overwrite)
        return ok, msg, {**extra, "kind": kind, "name": n}

    if kind == "hook":
        event, matcher, handler = md_ext.hook_entry(meta, body)
        ok, msg, extra = add_hook(event, handler, matcher)
        return ok, msg, {**extra, "kind": kind}

    # skill: SKILL.md text (+ references when installing a folder)
    meta.pop("type", None)
    files = {"SKILL.md": md_ext.render(meta, body), **(extra_files or {})}
    ok, msg, extra = add_skill(name or Path(filename).parent.name, files, overwrite)
    return ok, msg, {**extra, "kind": "skill", "name": name}


def export_md(kind: str, name: str) -> Result:
    """The .md you'd share for an installed extension."""
    from . import md_ext
    if kind == "agent":
        f = md_ext.agents_dir() / f"{name}.md"
        if not f.exists():
            return False, f"No agent `{name}`.", {}
        meta, body = md_ext.split(f.read_text())
        return True, "", {"text": md_ext.render({"type": "agent", **meta}, body), "file": f"{name}.md"}
    if kind == "tool":
        f = md_ext.http_tools_dir() / f"{name}.md"
        if not f.exists():
            return False, f"No Markdown tool `{name}` (built-in tools are Python code).", {}
        meta, body = md_ext.split(f.read_text())
        return True, "", {"text": md_ext.render({"type": "tool", **meta}, body), "file": f"{name}.md"}
    if kind == "skill":
        ok, msg, d = show_skill(name)
        if not ok:
            return ok, msg, {}
        return True, "", {"text": d["text"], "file": "SKILL.md",
                          "note": "This skill has more files; copy its folder to share them." if d["files"] else ""}
    if kind == "mcp":
        spec = list_mcp_servers()["servers"].get(name)
        if spec is None:
            return False, f"No MCP server `{name}`.", {}
        meta = {"type": "mcp", "name": name, "transport": spec.get("type", "http"), "url": spec.get("url", ""),
                **({"headers": spec["headers"]} if spec.get("headers") else {}),
                **({"disabled": True} if spec.get("disabled") else {})}
        return True, "", {"text": md_ext.render(meta, f"MCP server `{name}`."), "file": f"{name}.md"}
    if kind == "hook":
        cfg = _hooks.load_config()
        h = next((x for x in cfg.handlers if x.ref == name), None)
        if h is None:
            return False, f"No hook `{name}` (see `trippilot hooks list`).", {}
        meta: Dict[str, Any] = {"type": "hook", "event": h.event, "handler": h.type,
                                "timeout": h.timeout, "fail_mode": h.fail_mode}
        if h.matcher:
            meta["matcher"] = h.matcher
        if h.url:
            meta["url"] = h.url
        if h.function:
            meta["function"] = h.function
        slug = f"{h.event.lower()}-{h.type}"
        return True, "", {"text": md_ext.render(meta, h.prompt if h.type == "prompt" else ""), "file": f"{slug}.md"}
    return False, f"Unknown kind `{kind}`.", {}


def remove_md(kind: str, name: str) -> Result:
    from . import md_ext
    d = {"agent": md_ext.agents_dir(), "tool": md_ext.http_tools_dir()}.get(kind)
    if d is None:
        return False, f"Use `trippilot {kind}s remove` for {kind}s.", {}
    f = d / f"{name}.md"
    if not re.fullmatch(r"[a-z0-9_-]+", name or "") or not f.exists():
        return False, f"No {kind} `{name}`.", {}
    f.unlink()
    return True, f"Removed {kind} `{name}`.", {}
