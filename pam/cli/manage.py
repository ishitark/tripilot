"""`trippilot <area> <action>`: manage skills, MCP servers, hooks, permissions, memory
and schedules from the terminal. Talks to the backend's /api/admin endpoints, which
validate every change with the same rules the agent uses and reload it live.

  trippilot skills   list | show <name> | add <folder or SKILL.md> [--name N] [--force] | remove <name>
  trippilot mcp      list | add <name> <url> [--type http|sse] [--header "K: V"]... [--disabled] [--force]
                     | remove <name> | tools
  trippilot hooks    list | functions | remove <id>
                     | add <Event> (--function F | --url U | --prompt P) [--matcher RE]
                           [--timeout S] [--fail-mode open|closed]
  trippilot permissions list | allow|ask|deny|lock <rule> | remove allow|ask|deny|lock <rule>
  trippilot memory   list | add <fact> | edit <id> [<new text>] | forget <id>
  trippilot prompt   list | show <main|researcher|logistics|booking> [--full]
                     | edit <key> [--file F | --text T] [--local] | reset <key>
  trippilot instructions show | edit [--file F | --text T]      (memory/AGENTS.md house rules)
  trippilot tools    list | show <name> | edit <name> [--file F | --text T] | reset <name>
                     | enable <name> | disable <name> | ask <name> | auto <name>
  trippilot schedules list | add "<cron>" "<request>" | remove <id>
  trippilot doctor   check every extension file and MCP server
  trippilot agents   list | show <name> | remove <name>
  trippilot add      <file.md | folder> [--force] [--as agent|tool|mcp|hook|skill]
  trippilot export   <agent|tool|mcp|hook|skill> <name> [-o file.md]
  trippilot settings show | get <key> | set <key> <value> [--local] | unset <key> [--local]
                     | edit [--local] [--file F]          (settings.json; --local = settings.local.json)
  trippilot session  show <chat id> | refresh <chat id> | mode <chat id> [default|accept-writes|plan|autonomous|reset]

Extensions as Markdown (frontmatter + body; formats in pam/backend/agent/md_ext.py):
  agents/<name>.md   type: agent  (name, description, tools, model; body = its system prompt)
  tools/<name>.md    type: tool   (an HTTP API: method, url with {params}, params, headers, risk)
  mcp/<name>.md      type: mcp    (name, url, transport, headers)
  hooks/<name>.md    type: hook   (event, matcher, handler: prompt|http|function; body = prompt rubric)
  skills/<name>/SKILL.md          (Agent Skills; extra files in the folder go with it)
`trippilot add ./my-extensions` installs a whole folder in that layout.

Add --json to any command for raw JSON output.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AREAS = ("skills", "mcp", "hooks", "permissions", "memory", "schedules", "doctor", "prompt", "instructions",
         "tools", "agents", "add", "export", "settings", "session")
TEXT_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".sh", ".html", ".toml"}


class Api:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-PAM-Token", self.token)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode()
                return r.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"ok": False, "message": raw[:200] or f"HTTP {e.code}"}


class EditorError(Exception):
    pass


def edit_text(current: str, suffix: str = ".md") -> Optional[str]:
    """Open $VISUAL / $EDITOR (else nano, else vi) on `current`; None when unchanged or aborted."""
    import os
    import shutil
    import subprocess
    import tempfile
    editor = os.getenv("VISUAL") or os.getenv("EDITOR") or shutil.which("nano") or shutil.which("vi")
    if not editor:
        raise EditorError("No editor found. Set $EDITOR, or pass --file / --text.")
    with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False) as f:
        f.write(current)
        path = f.name
    try:
        if subprocess.call([*editor.split(), path]) != 0:
            raise EditorError("The editor exited with an error; nothing saved.")
        new = Path(path).read_text()
    finally:
        Path(path).unlink(missing_ok=True)
    if new.strip() == current.strip():
        print("No changes.")
        return None
    return new


def _new_text(a, current: str) -> Optional[str]:
    """--text, --file, or the editor."""
    if getattr(a, "text", None):
        return a.text
    if getattr(a, "file", None):
        return Path(a.file).expanduser().read_text()
    return edit_text(current)


def _out(args, data: Any, text: str) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else text)


def _result(args, status: int, d: Any) -> int:
    """Print an admin call's result; non-zero exit when it failed."""
    ok = 200 <= status < 300 and (not isinstance(d, dict) or d.get("ok", True))
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
    else:
        msg = (d.get("message") or d.get("error") or "") if isinstance(d, dict) else str(d)
        if status == 401:
            msg = "The backend refused the token. Check PAM_TOKEN."
        print(("✓ " if ok else "✗ ") + (msg or ("done" if ok else f"failed (HTTP {status})")))
        for w in (d.get("warnings") or []) if isinstance(d, dict) else []:
            print(f"  ! {w}")
        if isinstance(d, dict) and d.get("status"):
            print(f"  status: {d['status']}")
        if isinstance(d, dict) and d.get("tools"):
            print(f"  tools: {', '.join(d['tools'])}")
        if isinstance(d, dict) and d.get("id"):
            print(f"  id: {d['id']}")
    return 0 if ok else 1


# ------------------------------------------------------------------ skills
def _read_skill(path: Path) -> Tuple[str, Dict[str, str]]:
    """A folder containing SKILL.md, or a SKILL.md file → (folder name, {relpath: text})."""
    if path.is_file():
        folder, files = path.parent, {"SKILL.md": path.read_text()}
        return folder.name, files
    if not (path / "SKILL.md").exists():
        raise ValueError(f"{path} has no SKILL.md")
    files = {}
    for f in sorted(path.rglob("*")):
        if not f.is_file() or any(p.startswith(".") for p in f.relative_to(path).parts):
            continue
        if f.suffix.lower() not in TEXT_SUFFIXES and f.name != "SKILL.md":
            print(f"  skipped {f.relative_to(path)} (only text files are uploaded)")
            continue
        files[f.relative_to(path).as_posix()] = f.read_text()
    return path.name, files


def _frontmatter_name(text: str) -> Optional[str]:
    import re
    m = re.search(r"^---\s*\n(.*?)\n---", text, re.S)
    n = re.search(r"^name:\s*['\"]?([A-Za-z0-9_-]+)", m.group(1), re.M) if m else None
    return n.group(1) if n else None


def skills(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/skills")
        _, doc = api.call("GET", "/api/skills/problems")
        lines = [f"{s['name']:<22} {s['description'][:90]}" for s in d] or ["(no skills)"]
        lines += [f"! {p}" for p in (doc.get("problems") or [])]
        _out(a, {"skills": d, **doc}, "\n".join(lines))
        return 0
    if a.action == "show":
        st, d = api.call("GET", f"/api/admin/skills/{a.target}")
        if st != 200:
            return _result(a, st, d)
        _out(a, d, d["text"] + (f"\nfiles: {', '.join(d['files'])}" if d.get("files") else ""))
        return 0
    if a.action == "add":
        try:
            folder, files = _read_skill(Path(a.target).expanduser())
        except (OSError, ValueError) as e:
            print(f"✗ {e}")
            return 1
        name = a.name or _frontmatter_name(files.get("SKILL.md", "")) or folder
        return _result(a, *api.call("POST", "/api/admin/skills", {"name": name, "files": files, "overwrite": a.force}))
    if a.action == "remove":
        return _result(a, *api.call("DELETE", f"/api/admin/skills/{a.target}"))
    return 2


# ------------------------------------------------------------------ mcp
def mcp(api: Api, a) -> int:
    if a.action == "list":
        _, cfg = api.call("GET", "/api/admin/mcp")
        _, st = api.call("GET", "/api/mcp")
        status = (st.get("client") or {}).get("servers", {})
        lines = []
        for name, spec in (cfg.get("servers") or {}).items():
            state = "disabled" if spec.get("disabled") else status.get(name, "not loaded")
            lines.append(f"{name:<16} {spec.get('type', 'http'):<5} {spec.get('url', '')}  [{state}]")
        lines = lines or ["(no MCP servers; add one with `trippilot mcp add <name> <url>`)"]
        lines += [f"! {p}" for p in cfg.get("problems") or []]
        lines += ["", f"TripPilot's own MCP server: {api.base}/mcp/ (Authorization: Bearer <PAM_TOKEN>)"]
        _out(a, {"config": cfg, "status": st}, "\n".join(lines))
        return 0
    if a.action == "tools":
        _, st = api.call("GET", "/api/mcp")
        text = ("Tools TripPilot serves: " + ", ".join(st["server"]["tools"]) + "\n" +
                "Tools from connected servers: " + (", ".join(st["client"]["tools"]) or "none"))
        _out(a, st, text)
        return 0
    if a.action == "add":
        if not a.url:
            print("✗ usage: trippilot mcp add <name> <url>")
            return 2
        headers = {}
        for h in a.header or []:
            k, sep, v = h.partition(":")
            if not sep:
                k, sep, v = h.partition("=")
            if not sep:
                print(f"✗ header `{h}` must be 'Name: value'")
                return 2
            headers[k.strip()] = v.strip()
        body = {"name": a.target, "type": a.type, "url": a.url, "headers": headers,
                "disabled": a.disabled, "overwrite": a.force}
        return _result(a, *api.call("POST", "/api/admin/mcp", body))
    if a.action == "remove":
        return _result(a, *api.call("DELETE", f"/api/admin/mcp/{a.target}"))
    return 2


# ------------------------------------------------------------------ hooks
def hooks(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/hooks")
        lines = [f"{h['id']:<22} {h['event']:<18} {h['matcher']:<20} {h['type']:<8} {h['target'][:50]}"
                 f"  (timeout {h['timeout']:g}s, fail {h['failMode']})" for h in d.get("hooks", [])]
        lines = lines or ["(no hooks)"]
        lines += [f"! {p}" for p in d.get("problems") or []]
        _out(a, d, "\n".join(lines))
        return 0
    if a.action == "functions":
        _, d = api.call("GET", "/api/admin/hook-functions")
        text = "\n".join(f"{n:<26} {doc}" for n, doc in d["functions"].items()) + \
            "\n\nEvents: " + ", ".join(d["events"])
        _out(a, d, text)
        return 0
    if a.action == "add":
        kinds = [k for k in ("function", "url", "prompt") if getattr(a, k)]
        if len(kinds) != 1:
            print("✗ give exactly one of --function, --url or --prompt")
            return 2
        body = {"event": a.target, "matcher": a.matcher or "", "timeout": a.timeout, "failMode": a.fail_mode,
                "type": {"function": "function", "url": "http", "prompt": "prompt"}[kinds[0]],
                "function": a.function or "", "url": a.url or "", "prompt": a.prompt or ""}
        return _result(a, *api.call("POST", "/api/admin/hooks", body))
    if a.action == "remove":
        return _result(a, *api.call("DELETE", f"/api/admin/hooks/{a.target}"))
    return 2


# ------------------------------------------------------------------ permissions
def permissions(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/permissions")
        ask = sorted(t for t, tier in d.get("risk_tiers", {}).items() if tier in ("external_send", "booking")
                     and t not in d.get("deny", []) and t not in d.get("always_allowed", []))
        lines = [f"rules file: {d.get('source')}",
                 f"allow:  {', '.join(d.get('allow') or []) or '-'}",
                 f"ask:    {', '.join(d.get('ask') or []) or '-'}  (risky tools always ask: {', '.join(ask)})",
                 f"deny:   {', '.join(d.get('deny') or []) or '-'}",
                 f"locked: {', '.join(d.get('locked') or []) or '-'}",
                 f"always allowed by you: {', '.join(d.get('always_allowed') or []) or '-'}"]
        lines += [f"! {p}" for p in d.get("problems") or []]
        _out(a, d, "\n".join(lines))
        return 0
    kind = {"lock": "locked"}.get(a.action, a.action)
    if a.action == "remove":
        if not a.rule:
            print("✗ usage: trippilot permissions remove allow|ask|deny|lock <rule>")
            return 2
        kind, rule = {"lock": "locked"}.get(a.target, a.target), a.rule
        return _result(a, *api.call("POST", "/api/admin/permissions", {"kind": kind, "rule": rule, "remove": True}))
    return _result(a, *api.call("POST", "/api/admin/permissions", {"kind": kind, "rule": a.target}))


# ------------------------------------------------------------------ memory / schedules
def memory(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/memory")
        lines = [f"{f['id']}  {f['text']}  (saved {f['saved'][:10]})" for f in d.get("facts", [])]
        _out(a, d, "\n".join(lines) or "(nothing remembered)")
        return 0
    if a.action == "add":
        st, d = api.call("POST", "/api/memory", {"text": a.target})
        if isinstance(d, dict):
            d = {**d, "ok": d.get("status") in ("added", "updated", "duplicate"),
                 "message": {"added": "Remembered.", "updated": "Updated a similar fact.",
                             "duplicate": "Already remembered.", "empty": "Nothing to remember."}.get(d.get("status"), "")}
        return _result(a, st, d)
    if a.action == "edit":
        _, d = api.call("GET", "/api/memory")
        fact = next((f for f in d.get("facts", []) if f["id"] == a.target), None)
        if fact is None:
            print(f"✗ No fact `{a.target}`. `trippilot memory list` shows the ids.")
            return 1
        new = a.rule or _new_text(a, fact["text"])
        if new is None:
            return 0
        st, d = api.call("PUT", f"/api/memory/{a.target}", {"text": new.strip()})
        if isinstance(d, dict) and d.get("ok"):
            d = {**d, "message": f"Updated: {d['fact']['text']}"}
        return _result(a, st, d)
    if a.action in ("forget", "remove"):
        st, d = api.call("DELETE", f"/api/memory/{a.target}")
        if isinstance(d, dict):
            d = {**d, "message": "Forgotten." if d.get("ok") else f"No fact `{a.target}`."}
        return _result(a, st, d)
    return 2


def schedules(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/schedules")
        lines = [f"{s['id']}  {s['when']:<26} next {str(s.get('next_run') or '')[:16].replace('T', ' ')}  "
                 f"“{s['prompt'][:60]}”" for s in d.get("schedules", [])]
        _out(a, d, "\n".join(lines) or "(no schedules)")
        return 0
    if a.action == "add":
        if not a.rule:
            print('✗ usage: trippilot schedules add "<cron>" "<request>"')
            return 2
        st, d = api.call("POST", "/api/schedules", {"cron": a.target, "prompt": a.rule})
        if isinstance(d, dict) and st == 200:
            d = {**d, "ok": True, "message": f"Scheduled {d['id']}: next run {d['next_run'][:16].replace('T', ' ')}"}
        return _result(a, st, d)
    if a.action == "remove":
        st, d = api.call("DELETE", f"/api/schedules/{a.target}")
        if isinstance(d, dict):
            d = {**d, "message": "Stopped." if d.get("ok") else f"No schedule `{a.target}`."}
        return _result(a, st, d)
    return 2


def doctor(api: Api, a) -> int:
    st, d = api.call("GET", "/api/admin/doctor")
    if st != 200:
        return _result(a, st, d)
    bad = {k: v for k, v in d["problems"].items() if v}
    lines = [f"{'✓' if not d['problems'][k] else '✗'} {k}" + ("" if not d['problems'][k] else ": " + "; ".join(d['problems'][k]))
             for k in d["problems"]]
    lines += [f"{'✓' if str(v).startswith('ok') else '✗'} mcp server {k}: {v}" for k, v in d["mcp_servers"].items()]
    lines += [f"skills loaded: {', '.join(d['skills']) or 'none'} · hooks: {d['hooks']}"]
    _out(a, d, "\n".join(lines))
    down = [k for k, v in d["mcp_servers"].items() if not str(v).startswith("ok")]
    return 1 if bad or down else 0


def prompt(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/admin/prompts")
        lines = [f"{k:<11} {p['source']:<15} v{p['version'] or '-':<6} {len(p['text']):>6} chars   {p['name']}"
                 for k, p in d["prompts"].items()]
        lines += ["", "Edits publish to Langfuse (label production)" if d.get("langfuse")
                  else "Langfuse isn't configured: edits are saved as local overrides (prompts/<key>.md)",
                  "Safety, question and memory rules, the answer style and AGENTS.md are added in code."]
        _out(a, d, "\n".join(lines))
        return 0
    if not a.target:
        print("✗ name a prompt: main, researcher, logistics or booking")
        return 2
    if a.action == "show":
        st, d = api.call("GET", f"/api/admin/prompts/{a.target}?full={1 if a.full else 0}")
        if st != 200:
            return _result(a, st, d)
        head = f"# {d['name']} ({d['source']}{', v' + str(d['version']) if d.get('version') else ''})"
        _out(a, d, head + ("  [full: what the agent gets]" if a.full else "") + "\n\n" + d["text"] +
             (f"\n\n({d['note']})" if d.get("note") else ""))
        return 0
    if a.action == "edit":
        st, d = api.call("GET", f"/api/admin/prompts/{a.target}")
        if st != 200:
            return _result(a, st, d)
        new = _new_text(a, d["text"])
        if new is None:
            return 0
        return _result(a, *api.call("PUT", f"/api/admin/prompts/{a.target}", {"text": new, "local": a.local}))
    if a.action == "reset":
        return _result(a, *api.call("DELETE", f"/api/admin/prompts/{a.target}"))
    return 2


def instructions(api: Api, a) -> int:
    _, d = api.call("GET", "/api/admin/instructions")
    if a.action == "show":
        _out(a, d, d.get("text") or "(no AGENTS.md yet: `trippilot instructions edit` creates it)")
        return 0
    new = _new_text(a, d.get("text", ""))
    if new is None:
        return 0
    return _result(a, *api.call("PUT", "/api/admin/instructions", {"text": new}))


def _flat(d: Any, prefix: str = "") -> List[Tuple[str, Any]]:
    if isinstance(d, dict) and d and prefix != "hooks.":
        return [kv for k, v in d.items() for kv in _flat(v, f"{prefix}{k}.")]
    return [(prefix[:-1], d)]


def settings(api: Api, a) -> int:
    if a.action in ("show", "get"):
        _, d = api.call("GET", "/api/settings")
        if a.action == "get":
            if not a.target:
                print("✗ name a key, e.g. `trippilot settings get budgets.runMaxTools`")
                return 2
            cur: Any = d["settings"]
            for part in a.target.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    print(f"✗ `{a.target}` isn't a setting")
                    return 1
                cur = cur[part]
            _out(a, cur, json.dumps(cur, ensure_ascii=False))
            return 0
        locked = set(d["locked"])
        lines = [f"{k:<36} {json.dumps(v, ensure_ascii=False)}{'   (locked)' if k in locked else ''}"
                 for k, v in _flat(d["settings"]) if k != "locked"]
        lines += ["", f"Sources (later wins): {' → '.join(d['sources'])} → PAM_* env vars",
                  f"Default mode: {d['defaultMode']} · autonomous {'allowed' if d['autonomousAllowed'] else 'turned off'}"]
        lines += [f"! {p}" for p in d["problems"]]
        _out(a, d, "\n".join(lines))
        return 0
    if a.action == "edit":
        _, d = api.call("GET", f"/api/admin/settings/file?local={'true' if a.local else 'false'}")
        new = _new_text(a, d.get("text", "{}"))
        if new is None:
            return 0
        return _result(a, *api.call("PUT", "/api/admin/settings/file", {"text": new, "local": a.local}))
    if not a.target:
        print(f"✗ name a key, e.g. `trippilot settings {a.action} permissions.defaultMode`")
        return 2
    if a.action == "set":
        if a.rule is None:
            print("✗ give a value, e.g. `trippilot settings set budgets.runMaxTools 6`")
            return 2
        return _result(a, *api.call("POST", "/api/admin/settings", {"key": a.target, "value": a.rule, "local": a.local}))
    return _result(a, *api.call("POST", "/api/admin/settings", {"key": a.target, "unset": True, "local": a.local}))


def session(api: Api, a) -> int:
    if not a.target:
        print("✗ give a chat id (the CLI prints it; the web UI has it in the URL)")
        return 2
    if a.action == "mode":
        if a.rule is None:
            _, d = api.call("GET", f"/api/threads/{a.target}/snapshot")
            _out(a, d, d.get("mode", "?"))
            return 0
        st, d = api.call("PATCH", f"/api/threads/{a.target}", {"mode": a.rule})
        if 200 <= st < 300:
            d["message"] = f"Mode for {a.target}: {d['mode']}"
        return _result(a, st, d)
    if a.action == "refresh":
        st, d = api.call("POST", f"/api/threads/{a.target}/snapshot/refresh")
        if 200 <= st < 300:
            d["message"] = ("Already on the latest config." if d["old"] == d["new"] else
                            f"Moved to the latest config ({d['old'] or 'none'} → {d['new']}). " +
                            ("Changes: " + "; ".join(d["changes"]) if d["changes"] else ""))
        return _result(a, st, d)
    _, d = api.call("GET", f"/api/threads/{a.target}/snapshot")
    snap = d.get("snapshot")
    if not snap:
        _out(a, d, f"Mode: {d['mode']}. No snapshot yet (taken on the chat's first message)."
                   + ("" if d["enabled"] else " Snapshots are off (sessionSnapshot: false)."))
        return 0
    lines = [f"Mode:      {d['mode']}",
             f"Snapshot:  {snap['id']} (taken {snap['created_at']})",
             f"Model:     {snap['model']} · default mode {snap['defaultMode']}",
             f"Prompts:   {', '.join(f'{k} {v}' for k, v in snap['prompt_versions'].items()) or 'built-in'}",
             f"Tools: {snap['tools']} · skills: {', '.join(snap['skills']) or 'none'} · agents: "
             f"{', '.join(snap['agents']) or 'none'} · MCP: {', '.join(snap['mcp_servers']) or 'none'} · hooks: {snap['hooks']}"]
    if d["outdated"]:
        lines += ["", f"Config changed since ({d['latest']}):"] + [f"  - {c}" for c in d["changes"]]
        lines += [f"`trippilot session refresh {a.target}` moves this chat to it."]
    else:
        lines += ["", "Up to date with the current config."]
    _out(a, d, "\n".join(lines))
    return 0


def _rule(api: Api, kind: str, rule: str, remove: bool) -> Tuple[bool, str]:
    st, d = api.call("POST", "/api/admin/permissions", {"kind": kind, "rule": rule, "remove": remove})
    return (200 <= st < 300 and d.get("ok", False)), (d.get("message") if isinstance(d, dict) else str(d))


def tools(api: Api, a) -> int:
    if a.action == "list":
        _, d = api.call("GET", "/api/admin/tools")
        rows = d.get("tools", [])
        lines = [f"{'TOOL':<30} {'STATE':<6} {'TIER':<13} {'SOURCE':<12} DESCRIPTION"]
        for r in rows:
            state = r["decision"] + ("!" if r.get("circuit_open_s") else "")
            desc = ("* " if r.get("edited") else "") + r["description"].replace("\n", " ")
            lines.append(f"{r['name']:<30} {state:<6} {r['tier']:<13} {r['source']:<12} {desc[:70]}")
        lines += ["", "STATE: on = runs freely, asks = needs your approval, off = not given to the agent; "
                  "! = paused by the circuit breaker. * = description edited (tools.json)."]
        _out(a, d, "\n".join(lines))
        return 0
    if not a.target:
        print("✗ name a tool (see `trippilot tools list`)")
        return 2
    st, row = api.call("GET", f"/api/admin/tools/{a.target}")
    if st != 200:
        return _result(a, st, row)
    name = row["name"]
    if a.action == "show":
        args = row.get("args") or {}
        text = [f"{name}  ({row['source']}, tier {row['tier']}, {row['decision']})", "", row["description"]]
        if row.get("edited"):
            text += ["", "Original description:", row["original"]]
        if args:
            text += ["", "Arguments:"] + [f"  {k}: {v.get('type', '?')}" + (f" (default {v['default']!r})"
                                                                           if "default" in v else "")
                                         for k, v in args.items()]
        _out(a, row, "\n".join(text))
        return 0
    if a.action == "edit":
        new = _new_text(a, row["description"])
        if new is None:
            return 0
        return _result(a, *api.call("PUT", f"/api/admin/tools/{name}", {"text": new}))
    if a.action == "reset":
        return _result(a, *api.call("DELETE", f"/api/admin/tools/{name}"))
    if a.action == "remove":
        if row["source"] != "markdown":
            print(f"✗ `{name}` is a {row['source']} tool; only tools added from .md files can be removed "
                  f"(use `trippilot tools disable {name}` to turn it off).")
            return 1
        return _result(a, *api.call("DELETE", f"/api/admin/md-tools/{name}"))
    if row.get("locked_off") and a.action in ("enable", "ask", "auto"):
        print(f"✗ `{name}` can't be turned on: it would let the agent read any URL or email anyone.")
        return 1
    if a.action == "disable":
        ok, msg = _rule(api, "deny", name, remove=False)
        print(("✓ " if ok else "✗ ") + (f"`{name}` is off: the agent no longer gets it." if ok else msg))
        return 0 if ok else 1
    if a.action == "enable":
        ok, msg = _rule(api, "deny", name, remove=True)
        print(("✓ " if ok else "✗ ") + (f"`{name}` is on again." if ok else
                                          f"`{name}` wasn't turned off by a rule, so nothing changed."))
        return 0 if ok else 1
    if a.action == "ask":
        _rule(api, "allow", name, remove=True)
        ok, msg = _rule(api, "ask", name, remove=False)
        print(("✓ " if ok else "✗ ") + (f"`{name}` now asks for your approval first." if ok else msg))
        return 0 if ok else 1
    if a.action == "auto":
        _rule(api, "ask", name, remove=True)
        if row["tier"] in ("external_send", "booking"):
            ok, msg = _rule(api, "allow", name, remove=False)
            print(("✓ " if ok else "✗ ") + (f"`{name}` runs without asking now. It's a {row['tier']} tool: "
                                              f"`trippilot tools ask {name}` turns approval back on." if ok else msg))
            return 0 if ok else 1
        print(f"✓ `{name}` runs without asking.")
        return 0
    return 2


def agents(api: Api, a) -> int:
    _, d = api.call("GET", "/api/admin/agents")
    if a.action == "list":
        lines = [f"{x['name']:<24} {x['source']:<24} {x['description'][:70]}" for x in d.get("agents", [])]
        lines += [f"! {p}" for p in d.get("problems") or []]
        _out(a, d, "\n".join(lines))
        return 0
    if not a.target:
        print("✗ name an agent (see `trippilot agents list`)")
        return 2
    if a.action == "show":
        st, x = api.call("GET", f"/api/admin/export/agent/{a.target}")
        if st != 200:
            print(f"✗ No Markdown agent `{a.target}` (built-in agents are defined in code).")
            return 1
        _out(a, x, x["text"])
        return 0
    if a.action == "remove":
        return _result(a, *api.call("DELETE", f"/api/admin/agents/{a.target}"))
    return 2


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def _skill_folder_files(folder: Path) -> Dict[str, str]:
    files = {}
    for f in sorted(folder.rglob("*")):
        rel = f.relative_to(folder)
        if f.is_file() and f.name != "SKILL.md" and not any(p.startswith(".") for p in rel.parts) \
                and f.suffix.lower() in TEXT_SUFFIXES:
            files[rel.as_posix()] = f.read_text()
    return files


def add(api: Api, a) -> int:
    """Install one .md, a skill folder, or a whole folder of extensions."""
    root = Path(a.target or "").expanduser()
    if not a.target or not root.exists():
        print(f"✗ {a.target or 'nothing'}: no such file or folder")
        return 2
    jobs: List[Tuple[str, str, Dict[str, str]]] = []  # (display name, text, extra files)
    if root.is_file():
        files = _skill_folder_files(root.parent) if root.name == "SKILL.md" else {}
        jobs.append((str(root), root.read_text(), files))
    elif (root / "SKILL.md").exists():
        jobs.append((str(root / "SKILL.md"), (root / "SKILL.md").read_text(), _skill_folder_files(root)))
    else:
        skill_dirs = {p.parent for p in root.rglob("SKILL.md")}
        for f in sorted(root.rglob("*.md")):
            rel = f.relative_to(root)
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts):
                continue
            if f.name == "SKILL.md":
                jobs.append((str(rel), f.read_text(), _skill_folder_files(f.parent)))
            elif not any(d in f.parents for d in skill_dirs) and f.name.lower() != "readme.md":
                jobs.append((str(rel), f.read_text(), {}))
    if not jobs:
        print(f"✗ no .md extensions found in {root}")
        return 1
    failed = 0
    for shown, text, files in jobs:
        body = {"text": text, "filename": shown, "kind": a.type_opt, "overwrite": a.force, "files": files}
        st, d = api.call("POST", "/api/admin/install", body)
        ok = 200 <= st < 300 and isinstance(d, dict) and d.get("ok")
        failed += 0 if ok else 1
        if a.json:
            print(json.dumps({"file": shown, **(d if isinstance(d, dict) else {"error": d})}, ensure_ascii=False))
            continue
        kind = (d.get("kind") if isinstance(d, dict) else "") or "?"
        print(f"{'✓' if ok else '✗'} [{kind}] {shown}: {d.get('message') if isinstance(d, dict) else d}")
        for w in (d.get("warnings") or []) if isinstance(d, dict) else []:
            print(f"    ! {w}")
    if len(jobs) > 1 and not a.json:
        print(f"\n{len(jobs) - failed}/{len(jobs)} installed")
    return 1 if failed else 0


def export(api: Api, a) -> int:
    if not a.target:
        print("✗ usage: trippilot export <agent|tool|mcp|hook|skill> <name>")
        return 2
    st, d = api.call("GET", f"/api/admin/export/{a.action}/{a.target}")
    if st != 200:
        return _result(a, st, d)
    if a.output:
        Path(a.output).expanduser().write_text(d["text"])
        print(f"✓ wrote {a.output}" + (f"  ({d['note']})" if d.get("note") else ""))
    else:
        print(d["text"].rstrip())
        if d.get("note"):
            print(f"\n# {d['note']}", file=sys.stderr)
    return 0


HANDLERS = {"skills": skills, "mcp": mcp, "hooks": hooks, "permissions": permissions,
            "memory": memory, "schedules": schedules, "doctor": doctor,
            "prompt": prompt, "instructions": instructions, "tools": tools,
            "agents": agents, "add": add, "export": export, "settings": settings, "session": session}
ACTIONS = {
    "skills": ["list", "show", "add", "remove"],
    "mcp": ["list", "add", "remove", "tools"],
    "hooks": ["list", "add", "remove", "functions"],
    "permissions": ["list", "allow", "ask", "deny", "lock", "remove"],
    "memory": ["list", "add", "edit", "forget", "remove"],
    "prompt": ["list", "show", "edit", "reset"],
    "instructions": ["show", "edit"],
    "tools": ["list", "show", "edit", "reset", "enable", "disable", "ask", "auto", "remove"],
    "agents": ["list", "show", "remove"],
    "export": ["agent", "tool", "mcp", "hook", "skill"],
    "schedules": ["list", "add", "remove"],
    "doctor": [],
    "add": [],
    "settings": ["show", "get", "set", "unset", "edit"],
    "session": ["show", "refresh", "mode"],
}


def run(argv: List[str], base: str, token: str) -> int:
    area = argv[0]
    ap = argparse.ArgumentParser(prog=f"trippilot {area}", description=__doc__.split("\n\n")[0])
    if area == "add":
        ap.add_argument("target", help="a .md file, a skill folder, or a folder of extensions")
    elif ACTIONS[area]:
        ap.add_argument("action", nargs="?", default=ACTIONS[area][0], choices=ACTIONS[area])
        ap.add_argument("target", nargs="?", help="name, path, event, rule, fact or cron")
        ap.add_argument("rule", nargs="?", help="second value (permissions remove, schedules add)")
        ap.add_argument("url", nargs="?", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true", help="raw JSON output")
    ap.add_argument("--force", action="store_true", help="replace an existing skill or MCP server")
    ap.add_argument("--name", help="skills add: override the skill name")
    ap.add_argument("--type", default="http", choices=["http", "streamable_http", "sse"], help="mcp add")
    ap.add_argument("--header", action="append", help='mcp add: "Name: value" (repeatable; use ${ENV_VAR} for secrets)')
    ap.add_argument("--disabled", action="store_true", help="mcp add: save but don't connect")
    ap.add_argument("--matcher", help="hooks add: regex on the tool name (tool events)")
    ap.add_argument("--function", help="hooks add: registered hook function")
    ap.add_argument("--prompt", help="hooks add: rubric for the fast model ($ARGUMENTS = event JSON)")
    ap.add_argument("--hook-url", dest="url_opt", help="hooks add: webhook URL (alias: --url)")
    ap.add_argument("--timeout", type=float, default=10, help="hooks add: seconds")
    ap.add_argument("--fail-mode", default="open", choices=["open", "closed"], help="hooks add")
    ap.add_argument("--file", help="prompt/instructions/memory edit: take the new text from a file")
    ap.add_argument("--text", help="prompt/instructions/memory edit: the new text")
    ap.add_argument("--local", action="store_true",
                    help="prompt edit: a local override, not a Langfuse version; settings: settings.local.json")
    ap.add_argument("--full", action="store_true", help="prompt show: what the agent actually gets")
    ap.add_argument("--as", dest="type_opt", choices=["agent", "tool", "mcp", "hook", "skill"],
                    help="add: the kind, when the file doesn't say (type: in its frontmatter)")
    ap.add_argument("-o", "--output", help="export: write to this file instead of printing")
    # `--url` belongs to hooks add; for mcp add the URL is positional.
    rest = list(argv[1:])
    if area == "hooks" and "--url" in rest:
        rest[rest.index("--url")] = "--hook-url"
    a = ap.parse_args(rest)
    if not hasattr(a, "action"):
        a.action = None
    if area == "mcp":
        a.url = a.rule  # trippilot mcp add <name> <url>
    elif area == "hooks":
        a.url = a.url_opt
    try:
        return HANDLERS[area](Api(base, token), a)
    except (EditorError, OSError) as e:
        if isinstance(e, urllib.error.URLError):
            raise
        print(f"✗ {e}")
        return 1
    except urllib.error.URLError as e:
        print(f"✗ can't reach the backend at {base} ({e.reason}). Start it with `python pam/backend/main.py`.",
              file=sys.stderr)
        return 1
