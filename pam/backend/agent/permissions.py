"""Permission rules (harness catalog: Permission rules, Risk tiers).

Rules live in permissions.json (path: PAM_PERMISSIONS_FILE, default next to
main.py), in Claude Code's shape:

    {"permissions": {"allow": [...], "ask": [...], "deny": [...]}}

A rule is a tool-name glob (`book_*`, `mcp__billing__*`) optionally followed by
an argument glob in parentheses: `email_itinerary(*@example.com)` matches when
any string argument matches. Precedence: deny > ask > allow > default.

Default when no rule matches: the tool's risk tier and the chat's mode decide
(harness catalog: Modes; agent/settings.py):
  default        write tools ask; external-send and booking tools ask
  accept-writes  writes run; external-send and booking tools ask
  plan           read tools only (the plan graph never gets the others)
  autonomous     everything runs, except deny rules, `ask` rules and locked
                 tools; admins turn it off with permissions.disableAutonomousMode
An external-send or booking tool skips asking outside autonomous mode only
when a tool-level `allow` rule names it exactly. `permissions` in settings.json
are merged with this file's rules.

Tool-level decisions are applied when the agent is built (denied tools are not
given to the agent, ask tools get interrupt_on). Argument-level deny rules are
checked at call time in the tool wrapper. A broken file never loosens policy:
it is reported and the built-in defaults are used.

"Always allow" from an approval card writes an exact tool-level allow rule to
permissions.local.json (git-ignored, like Claude Code's settings.local.json).
Tools matching a `locked` glob in permissions.json can't be allowed that way.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# Risk tier per tool. Tools not listed are "read".
RISK_TIERS: Dict[str, str] = {
    "save_trip": "write", "update_trip": "write", "create_packing_list": "write",
    "export_itinerary": "write", "create_calendar_file": "write",
    "email_itinerary": "external_send", "set_reminder": "external_send",
    "gmail_send": "external_send",
    "book_hotel": "booking", "book_cab": "booking",
}
ALWAYS_ASK_TIERS = {"external_send", "booking", "destructive"}
WRITE_TIERS = {"write"}

DEFAULT_RULES = {"allow": [], "ask": [], "deny": ["gmail_send", "page_reader"]}

_RULE = re.compile(r"^\s*([A-Za-z0-9_*?\[\]-]+)\s*(?:\((.*)\))?\s*$")


@dataclass
class Rule:
    raw: str
    tool: str
    arg: Optional[str] = None

    def matches_tool(self, name: str) -> bool:
        return fnmatch.fnmatchcase(name, self.tool)

    def matches(self, name: str, args: Optional[Dict[str, Any]]) -> bool:
        if not self.matches_tool(name):
            return False
        if self.arg is None:
            return True
        vals = [str(v) for v in (args or {}).values() if isinstance(v, (str, int, float))]
        return any(fnmatch.fnmatch(v.lower(), self.arg.lower()) for v in vals)


@dataclass
class Policy:
    allow: List[Rule] = field(default_factory=list)
    ask: List[Rule] = field(default_factory=list)
    deny: List[Rule] = field(default_factory=list)
    source: str = "built-in defaults"
    problems: List[str] = field(default_factory=list)
    locked: List[str] = field(default_factory=list)
    local_allow: List[str] = field(default_factory=list)

    # ---- decisions
    def decide(self, tool: str, args: Optional[Dict[str, Any]] = None, mode: Optional[str] = None) -> str:
        """allow | ask | deny for one call. args=None means tool-level (build time).
        mode=None: the default mode from settings."""
        level = (lambda r: r.matches(tool, args)) if args is not None else \
                (lambda r: r.arg is None and r.matches_tool(tool))
        if any(level(r) for r in self.deny):
            return "deny"
        if any(level(r) for r in self.ask):
            return "ask"
        mode = resolve_mode(mode)
        tier = RISK_TIERS.get(tool, "read")
        if tier in ALWAYS_ASK_TIERS:
            if mode == "autonomous" and not self.is_locked(tool):
                return "allow"
            # Only an explicit, tool-level allow naming this exact tool skips approval.
            explicit = any(r.arg is None and r.tool == tool for r in self.allow)
            return "allow" if explicit else "ask"
        if tier in WRITE_TIERS and mode in ("default", "plan"):
            allowed = any(r.arg is None and r.matches_tool(tool) for r in self.allow)
            return "allow" if allowed else "ask"
        return "allow"

    def agent_tools(self, names: Iterable[str]) -> List[str]:
        return [n for n in names if self.decide(n) != "deny"]

    def interrupt_on(self, names: Iterable[str], mode: Optional[str] = None) -> Dict[str, bool]:
        return {n: True for n in names if self.decide(n, mode=mode) == "ask"}

    def check_call(self, tool: str, args: Dict[str, Any]) -> Optional[str]:
        """Call-time check for argument-level deny rules. Returns a model-facing error or None."""
        for r in self.deny:
            if r.arg is not None and r.matches(tool, args):
                return (f"Blocked by policy rule `{r.raw}`. Do not retry this call; tell the user "
                        "this action isn't allowed and suggest another way.")
        return None

    def is_locked(self, tool: str) -> bool:
        return any(fnmatch.fnmatchcase(tool, g) for g in self.locked)

    def describe(self) -> Dict[str, Any]:
        return {"source": self.source, "problems": self.problems,
                "allow": [r.raw for r in self.allow], "ask": [r.raw for r in self.ask],
                "deny": [r.raw for r in self.deny], "locked": self.locked,
                "always_allowed": self.local_allow, "risk_tiers": RISK_TIERS,
                "mode": resolve_mode(None)}


def resolve_mode(mode: Optional[str]) -> str:
    """A chat's stored mode → the mode in force (autonomous falls back when an admin disabled it)."""
    from .settings import current, norm_mode
    s = current()
    m = norm_mode(mode) if mode else s.default_mode()
    if m is None:
        m = s.default_mode()
    if m == "autonomous" and not s.autonomous_allowed():
        return "default"
    return m


def parse_rule(raw: Any) -> Tuple[Optional[Rule], Optional[str]]:
    if not isinstance(raw, str):
        return None, f"rule {raw!r} is not a string"
    m = _RULE.match(raw)
    if not m:
        return None, f"rule {raw!r} is not `tool` or `tool(arg-glob)`"
    return Rule(raw.strip(), m.group(1), m.group(2).strip() if m.group(2) is not None else None), None


def build_policy(data: Dict[str, Any], source: str) -> Policy:
    pol = Policy(source=source)
    perms = data.get("permissions", data) if isinstance(data, dict) else None
    if not isinstance(perms, dict):
        pol.problems.append("expected an object with a `permissions` key")
        perms = {}
    locked = data.get("locked", []) if isinstance(data, dict) else []
    if isinstance(locked, list):
        pol.locked = [str(g) for g in locked]
    else:
        pol.problems.append("`locked` must be a list of tool globs")
    for key in perms:
        if key not in ("allow", "ask", "deny"):
            pol.problems.append(f"unknown key `{key}` ignored")
    for kind in ("allow", "ask", "deny"):
        rules = perms.get(kind, [])
        if not isinstance(rules, list):
            pol.problems.append(f"`{kind}` must be a list")
            continue
        for raw in rules:
            rule, err = parse_rule(raw)
            if err:
                pol.problems.append(err)
            else:
                getattr(pol, kind).append(rule)
    # The defaults' deny list always applies: a rules file can't hand the agent gmail_send.
    for raw in DEFAULT_RULES["deny"]:
        if not any(r.raw == raw for r in pol.deny):
            pol.deny.append(parse_rule(raw)[0])  # type: ignore[arg-type]
    return pol


def default_path() -> Path:
    env = os.getenv("PAM_PERMISSIONS_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "permissions.json"


def local_path(main_path: Optional[Path] = None) -> Path:
    p = Path(main_path) if main_path else default_path()
    return p.with_name(p.stem + ".local.json")


def _read_local(path: Path) -> List[str]:
    try:
        data = json.loads(path.read_text())
        return [str(x) for x in data.get("permissions", {}).get("allow", []) if isinstance(x, str)]
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"[permissions] {path.name} ignored: {e}")
        return []


def read_rules(path: Optional[Path] = None) -> Tuple[Dict[str, Any], str, List[str]]:
    """permissions.json as data (what a session snapshot freezes)."""
    p = Path(path) if path else default_path()
    if not p.exists():
        return {"permissions": DEFAULT_RULES}, "built-in defaults", []
    try:
        return json.loads(p.read_text()), str(p.name), []
    except Exception as e:
        return ({"permissions": DEFAULT_RULES}, "built-in defaults",
                [f"{p.name} could not be read ({e}); using built-in defaults"])


def policy_from(data: Dict[str, Any], source: str, settings_perms: Optional[Dict[str, Any]] = None) -> Policy:
    """permissions.json data + settings.json `permissions` rules → one Policy."""
    merged = json.loads(json.dumps(data)) if isinstance(data, dict) else data
    if isinstance(merged, dict) and settings_perms:
        perms = merged.setdefault("permissions", {}) if "permissions" in merged else merged
        for kind in ("allow", "ask", "deny"):
            extra = [r for r in settings_perms.get(kind) or [] if r not in (perms.get(kind) or [])]
            if extra:
                perms[kind] = list(perms.get(kind) or []) + extra
        if any(settings_perms.get(k) for k in ("allow", "ask", "deny")):
            source = f"{source} + settings.json"
    return build_policy(merged, source)


def _settings_perms() -> Dict[str, Any]:
    from .settings import live
    return live().get("permissions") or {}


def load_policy(path: Optional[Path] = None) -> Policy:
    p = Path(path) if path else default_path()
    data, source, problems = read_rules(p)
    pol = policy_from(data, source, _settings_perms())
    if problems:
        pol.problems += problems
        return pol  # a broken team file never gets loosened by local grants
    add_local_grants(pol, p)
    return pol


def add_local_grants(pol: Policy, p: Optional[Path] = None) -> None:
    """Always-allow grants from permissions.local.json (live even inside a frozen session:
    they're the user's own answers on approval cards)."""
    p = Path(p) if p else default_path()
    for name in _read_local(local_path(p)):
        if pol.is_locked(name):
            pol.problems.append(f"always-allow for `{name}` ignored: locked in {p.name}")
        elif _RULE.match(name) and "(" not in name:
            pol.local_allow.append(name)
            pol.allow.append(Rule(name, name))


def always_allow(tool: str, path: Optional[Path] = None) -> Optional[str]:
    """Remember "always allow" for one tool. Returns an error message, or None when saved."""
    pol = load_policy(path)
    if pol.decide(tool) == "deny":
        return f"`{tool}` is blocked by policy and can't be allowed."
    if pol.is_locked(tool):
        return f"`{tool}` is locked by the team policy, so it will keep asking."
    if any(r.arg is None and r.matches_tool(tool) for r in pol.ask):
        return f"`{tool}` has an `ask` rule in {pol.source}, so it will keep asking."
    lp = local_path(path)
    names = _read_local(lp)
    if tool not in names:
        names.append(tool)
        lp.write_text(json.dumps({"permissions": {"allow": names}}, indent=2) + "\n")
    reload_policy()
    return None


def clear_always_allow(path: Optional[Path] = None) -> List[str]:
    lp = local_path(path)
    names = _read_local(lp)
    if lp.exists():
        lp.unlink()
    reload_policy()
    return names


_POLICY: Optional[Policy] = None


_SNAP_POLICIES: Dict[str, Policy] = {}


def policy() -> Policy:
    """The policy for the running chat: its session snapshot's rules if one is active."""
    from .snapshot import active
    snap = active.get()
    if snap is not None:
        pol = _SNAP_POLICIES.get(snap.id)
        if pol is None:
            pol = policy_from(snap.permissions, f"snapshot {snap.id}",
                              (snap.settings or {}).get("permissions") or {})
            add_local_grants(pol)
            _SNAP_POLICIES[snap.id] = pol
        return pol
    return live_policy()


def live_policy() -> Policy:
    global _POLICY
    if _POLICY is None:
        _POLICY = load_policy()
        for msg in _POLICY.problems:
            print(f"[permissions] {msg}")
    return _POLICY


def reload_policy() -> Policy:
    global _POLICY
    _POLICY = None
    _SNAP_POLICIES.clear()  # always-allow grants are re-read for every session
    return live_policy()
