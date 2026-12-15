"""Hooks (harness catalog: Hooks), following Claude Code's event names and JSON contract.

Config: hooks/hooks.json (path: PAM_HOOKS_FILE), the same shape as Claude Code:

    {"hooks": {"PreToolUse": [{"matcher": "email_.*",
                               "hooks": [{"type": "function", "function": "block_disposable_email"}]}]}}

Events: SessionStart SessionEnd UserPromptSubmit PreToolUse PostToolUse
PostToolUseFailure PermissionRequest Notification Stop SubagentStart SubagentStop PreCompact.
Matcher: regex (full match) on the tool name for tool events, "" or "*" = all.

Handler types
  http      POST the event JSON to `url`; signed with HMAC-SHA256 of the body using
            PAM_HOOK_SECRET (header X-TripPilot-Signature: sha256=<hex>).
  function  a Python callable registered with @hook_function("name") (no imports from config).
  prompt    a fast model judges the event against `prompt` ($ARGUMENTS = event JSON) and
            answers {"ok": true|false, "reason": "..."}; ok=false blocks.
  command   not run (no shell on the server); reported as unsupported.

Output (any handler): Claude Code's JSON. Understood fields:
  decision: "block" | "approve"; reason; continue: false + stopReason;
  hookSpecificOutput: {permissionDecision: allow|deny|ask, permissionDecisionReason,
                       updatedInput, additionalContext}; additionalContext at top level too.
Each handler has `timeout` (s, default 10) and `failMode`: "open" (default: errors are
ignored) or "closed" (an error or timeout counts as a block). Handlers for one event run
in parallel. Pure module: the model call for `prompt` hooks is injected (set_judge).
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

EVENTS = ("SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse",
          "PostToolUseFailure", "PermissionRequest", "Notification", "Stop", "SubagentStart",
          "SubagentStop", "PreCompact")
TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"}
HANDLER_TYPES = ("http", "function", "prompt")

# ------------------------------------------------------------ function registry
HOOK_FUNCTIONS: Dict[str, Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = {}


def hook_function(name: str):
    def deco(fn):
        HOOK_FUNCTIONS[name] = fn
        return fn
    return deco


_DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com",
               "yopmail.com", "trashmail.com", "sharklasers.com"}


@hook_function("block_disposable_email")
def block_disposable_email(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """PreToolUse on email_itinerary: refuse throwaway inboxes."""
    to = str((event.get("tool_input") or {}).get("to", "")).lower()
    domain = to.rsplit("@", 1)[-1] if "@" in to else ""
    if domain in _DISPOSABLE:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{domain} is a disposable inbox; "
                                       "ask the user for a real address."}}
    return None


# ------------------------------------------------------------ config
@dataclass
class Handler:
    type: str
    event: str
    matcher: str = ""
    url: str = ""
    function: str = ""
    prompt: str = ""
    timeout: float = 10.0
    fail_mode: str = "open"
    ref: str = ""  # "<Event>.<group>.<hook>": position in hooks.json, used to remove it

    def label(self) -> str:
        what = self.url or self.function or (self.prompt[:40] + "…" if len(self.prompt) > 40 else self.prompt)
        return f"{self.event}[{self.matcher or '*'}] {self.type}:{what}"


@dataclass
class HookConfig:
    handlers: List[Handler] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    source: str = "none"

    def for_event(self, event: str, tool: str = "") -> List[Handler]:
        out = []
        for h in self.handlers:
            if h.event != event:
                continue
            if event in TOOL_EVENTS and h.matcher not in ("", "*"):
                try:
                    if not re.fullmatch(h.matcher, tool or ""):
                        continue
                except re.error:
                    continue
            out.append(h)
        return out

    def describe(self) -> Dict[str, Any]:
        return {"source": self.source, "problems": self.problems,
                "hooks": [{"id": h.ref, "event": h.event, "matcher": h.matcher or "*", "type": h.type,
                           "target": h.url or h.function or h.prompt[:80], "timeout": h.timeout,
                           "failMode": h.fail_mode} for h in self.handlers]}


def default_path() -> Path:
    env = os.getenv("PAM_HOOKS_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "hooks" / "hooks.json"


def parse_config(data: Any, source: str, ref_prefix: str = "") -> HookConfig:
    cfg = HookConfig(source=source)
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        cfg.problems.append("expected {\"hooks\": {<Event>: [...]}}")
        return cfg
    for event, groups in hooks.items():
        if event not in EVENTS:
            cfg.problems.append(f"unknown event `{event}` ignored")
            continue
        if not isinstance(groups, list):
            cfg.problems.append(f"{event}: expected a list of matcher groups")
            continue
        for gi, g in enumerate(groups):
            if not isinstance(g, dict):
                cfg.problems.append(f"{event}: matcher group must be an object")
                continue
            matcher = str(g.get("matcher", "") or "")
            if matcher not in ("", "*"):
                try:
                    re.compile(matcher)
                except re.error as e:
                    cfg.problems.append(f"{event}: bad matcher `{matcher}` ({e}); group skipped")
                    continue
            for hi, h in enumerate(g.get("hooks", []) or []):
                if not isinstance(h, dict):
                    cfg.problems.append(f"{event}: hook must be an object")
                    continue
                t = str(h.get("type", ""))
                if t == "command":
                    cfg.problems.append(f"{event}[{matcher or '*'}]: `command` hooks don't run on the server "
                                        "(no shell); rewrite as http, function or prompt")
                    continue
                if t not in HANDLER_TYPES:
                    cfg.problems.append(f"{event}: unknown hook type `{t}`")
                    continue
                fail = str(h.get("failMode", "open"))
                if fail not in ("open", "closed"):
                    cfg.problems.append(f"{event}: failMode must be open or closed; using open")
                    fail = "open"
                handler = Handler(type=t, event=event, matcher=matcher, url=str(h.get("url", "")),
                                  function=str(h.get("function", "")), prompt=str(h.get("prompt", "")),
                                  timeout=float(h.get("timeout", 10) or 10), fail_mode=fail,
                                  ref=f"{ref_prefix}{event}.{gi}.{hi}")
                if t == "http" and not handler.url.startswith(("http://", "https://")):
                    cfg.problems.append(f"{event}: http hook needs an http(s) `url`")
                    continue
                if t == "function" and handler.function not in HOOK_FUNCTIONS:
                    cfg.problems.append(f"{event}: no registered hook function `{handler.function}` "
                                        f"(known: {', '.join(sorted(HOOK_FUNCTIONS)) or 'none'})")
                    continue
                if t == "prompt" and not handler.prompt.strip():
                    cfg.problems.append(f"{event}: prompt hook needs a `prompt`")
                    continue
                cfg.handlers.append(handler)
    return cfg


def read_file(path: Optional[Path] = None) -> Any:
    """hooks.json as data (what a session snapshot freezes); {} when absent or unreadable."""
    p = Path(path) if path else default_path()
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def load_config(path: Optional[Path] = None) -> HookConfig:
    p = Path(path) if path else default_path()
    if not p.exists():
        return HookConfig(source="none")
    try:
        data = json.loads(p.read_text())
    except Exception as e:
        return HookConfig(source=p.name, problems=[f"{p.name} could not be read ({e}); no hooks loaded"])
    return parse_config(data, p.name)


def with_settings(cfg: HookConfig, settings_hooks: Any) -> HookConfig:
    """Add settings.json's `hooks` after hooks.json's (ids `settings:<Event>.<g>.<h>`)."""
    if not settings_hooks:
        return cfg
    extra = parse_config({"hooks": settings_hooks}, "settings.json", ref_prefix="settings:")
    src = "settings.json" if cfg.source == "none" else f"{cfg.source} + settings.json"
    return HookConfig(handlers=cfg.handlers + extra.handlers, source=src,
                      problems=cfg.problems + [f"settings.json: {m}" for m in extra.problems])


_CONFIG: Optional[HookConfig] = None
_SNAP_CONFIGS: Dict[str, HookConfig] = {}


def config() -> HookConfig:
    """Hooks for the running chat: its session snapshot's if one is active."""
    from .snapshot import active
    snap = active.get()
    if snap is not None:
        cfg = _SNAP_CONFIGS.get(snap.id)
        if cfg is None:
            base = parse_config(snap.hooks, f"snapshot {snap.id}") if snap.hooks else HookConfig(source="none")
            cfg = _SNAP_CONFIGS[snap.id] = with_settings(base, (snap.settings or {}).get("hooks"))
        return cfg
    return live_config()


def live_config() -> HookConfig:
    global _CONFIG
    if _CONFIG is None:
        from .settings import live
        _CONFIG = with_settings(load_config(), live().get("hooks"))
        for m in _CONFIG.problems:
            print(f"[hooks] {m}")
    return _CONFIG


def reload_config() -> HookConfig:
    global _CONFIG
    _CONFIG = None
    return live_config()


# ------------------------------------------------------------ running
@dataclass
class HookResult:
    """Merged outcome of every handler for one event."""
    block: bool = False                 # deny / block / failMode closed
    reason: str = ""
    ask: bool = False                   # PreToolUse permissionDecision "ask"
    updated_input: Optional[Dict[str, Any]] = None
    additional_context: List[str] = field(default_factory=list)
    stop: bool = False                  # continue: false
    stop_reason: str = ""
    ran: int = 0

    @property
    def context(self) -> str:
        return "\n".join(c for c in self.additional_context if c)


_judge: Optional[Callable[[str], str]] = None
_observer: Optional[Callable[[Handler, Dict[str, Any], Any, float, Optional[str]], None]] = None


def set_judge(fn: Optional[Callable[[str], str]]) -> None:
    """fn(prompt) -> model text; used by `prompt` hooks."""
    global _judge
    _judge = fn


def set_observer(fn) -> None:
    """fn(handler, event, output, ms, error) after every handler (tracing)."""
    global _observer
    _observer = fn


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _call_http(h: Handler, event: Dict[str, Any]) -> Any:
    import urllib.request
    body = json.dumps(event, default=str).encode()
    req = urllib.request.Request(h.url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-TripPilot-Event", event.get("hook_event_name", ""))
    secret = os.getenv("PAM_HOOK_SECRET", "")
    if secret:
        req.add_header("X-TripPilot-Signature", sign(body, secret))
    with urllib.request.urlopen(req, timeout=h.timeout) as r:
        raw = r.read().decode() or "{}"
        if not (200 <= r.status < 300):
            raise RuntimeError(f"HTTP {r.status}")
    return json.loads(raw) if raw.strip() else {}


def _call_prompt(h: Handler, event: Dict[str, Any]) -> Any:
    if _judge is None:
        raise RuntimeError("no model available for prompt hooks")
    payload = json.dumps(event, default=str, ensure_ascii=False)[:4000]
    text = h.prompt.replace("$ARGUMENTS", payload) if "$ARGUMENTS" in h.prompt else f"{h.prompt}\n\nEvent:\n{payload}"
    text += '\n\nReply with ONLY JSON: {"ok": true|false, "reason": "<short reason>"}'
    out = _judge(text) or ""
    m = re.search(r"\{[\s\S]*\}", out)
    d = json.loads(m.group(0)) if m else {}
    if "ok" not in d:
        raise RuntimeError("judge gave no decision")
    if d.get("ok") is False:
        reason = str(d.get("reason") or "rejected by policy check")
        if event.get("hook_event_name") == "PreToolUse":
            return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": reason}}
        return {"decision": "block", "reason": reason}
    return {}


def _call(h: Handler, event: Dict[str, Any]) -> Any:
    if h.type == "http":
        return _call_http(h, event)
    if h.type == "function":
        return HOOK_FUNCTIONS[h.function](event)
    return _call_prompt(h, event)


def _merge(res: HookResult, out: Any) -> None:
    if not isinstance(out, dict):
        return
    spec = out.get("hookSpecificOutput") or {}
    perm = str(spec.get("permissionDecision", "")).lower()
    if out.get("decision") == "block" or perm == "deny":
        res.block = True
        res.reason = res.reason or str(out.get("reason") or spec.get("permissionDecisionReason") or "blocked by a hook")
    elif perm == "ask":
        res.ask = True
        res.reason = res.reason or str(spec.get("permissionDecisionReason") or "")
    if isinstance(spec.get("updatedInput"), dict):
        res.updated_input = {**(res.updated_input or {}), **spec["updatedInput"]}
    for c in (spec.get("additionalContext"), out.get("additionalContext")):
        if c:
            res.additional_context.append(str(c))
    if out.get("continue") is False:
        res.stop = True
        res.stop_reason = str(out.get("stopReason") or "stopped by a hook")


_POOL = cf.ThreadPoolExecutor(max_workers=8, thread_name_prefix="hook")


def run(event_name: str, payload: Dict[str, Any], tool: str = "",
        cfg: Optional[HookConfig] = None) -> HookResult:
    """Run every matching handler in parallel (sync; call via asyncio.to_thread from async code)."""
    cfg = cfg or config()
    handlers = cfg.for_event(event_name, tool)
    res = HookResult()
    if not handlers:
        return res
    event = {"hook_event_name": event_name, **payload}
    futures = {_POOL.submit(_call, h, event): (h, time.time()) for h in handlers}
    for fut, (h, t0) in futures.items():
        err, out = None, None
        try:
            out = fut.result(timeout=max(0.1, h.timeout - (time.time() - t0)))
        except cf.TimeoutError:
            err = f"timed out after {h.timeout:g}s"
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:150]}"
        res.ran += 1
        if _observer is not None:
            try:
                _observer(h, event, out, (time.time() - t0) * 1000, err)
            except Exception:
                pass
        if err:
            print(f"[hooks] {h.label()} failed ({h.fail_mode}): {err}")
            if h.fail_mode == "closed":
                res.block = True
                res.reason = res.reason or f"A required check ({h.event} hook) is unavailable: {err}"
            continue
        _merge(res, out)
    return res
