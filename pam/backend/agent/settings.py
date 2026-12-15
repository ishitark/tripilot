"""Layered settings (harness catalog: Settings, Scopes, Modes).

One settings.json (path: PAM_SETTINGS_FILE, default next to main.py), in Claude
Code's shape where it applies, plus TripPilot's own keys:

    {
      "model": "gemini/gemini-3.5-flash-lite",
      "env": {"PAM_SCHEDULER": "1"},
      "permissions": {"allow": [], "ask": [], "deny": [],
                      "defaultMode": "accept-writes", "disableAutonomousMode": false},
      "hooks": {"PreToolUse": [...]},
      "budgets": {"runMaxTokens": 150000, "runMaxCostUsd": 0.5, "runMaxSeconds": 150,
                  "runMaxTools": 4, "threadMaxTokens": 2000000},
      "guardrails": {"maskInput": true},
      "modelRoles": {"fast": "groq/llama-3.1-8b-instant"},
      "sessionSnapshot": true,
      "locked": ["permissions.disableAutonomousMode"]
    }

Scopes, later wins: built-in defaults → settings.json (team, committed) →
settings.local.json (this machine, git-ignored) → PAM_* env vars. Keys listed
in settings.json's `locked` keep the settings.json value: local files and env
vars can't change them. `permissions` and `hooks` here are merged with
permissions.json and hooks.json, which the CLI keeps editing. Secrets never go
in settings files; they stay in .env.

A chat reads the settings frozen in its session snapshot (agent/snapshot.py),
so edits reach new chats.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MODES = ("default", "accept-writes", "plan", "autonomous")
# Claude Code's names, accepted as aliases.
MODE_ALIASES = {"acceptEdits": "accept-writes", "accept-edits": "accept-writes",
                "bypassPermissions": "autonomous", "bypass": "autonomous"}

BUILTIN: Dict[str, Any] = {
    "model": "gemini/gemini-3.5-flash-lite",
    "env": {},
    "permissions": {"allow": [], "ask": [], "deny": [], "defaultMode": "default",
                    "disableAutonomousMode": False},
    "hooks": {},
    "budgets": {"runMaxTokens": 150_000, "runMaxCostUsd": 0.50, "runMaxSeconds": 150,
                "runMaxTools": 4, "threadMaxTokens": 2_000_000,
                "subagentMaxTools": 6, "subagentMaxSeconds": 90},
    "context": {"clearToolResultsAt": 40_000, "keepToolResults": 4},
    "outputStyle": "default",
    "guardrails": {"maskInput": True},
    "modelRoles": {},
    "fallbackModels": ["openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
                       "groq/openai/gpt-oss-120b", "cerebras/gpt-oss-120b"],
    "sessionSnapshot": True,
    "locked": [],
}

# Dotted key → env var that overrides it (the env names TripPilot always used).
ENV_KEYS = {
    "budgets.runMaxTokens": "PAM_RUN_MAX_TOKENS", "budgets.runMaxCostUsd": "PAM_RUN_MAX_COST_USD",
    "budgets.runMaxSeconds": "PAM_RUN_MAX_SECONDS", "budgets.runMaxTools": "PAM_RUN_MAX_TOOLS",
    "budgets.threadMaxTokens": "PAM_THREAD_MAX_TOKENS",
    "permissions.defaultMode": "PAM_DEFAULT_MODE",
    "sessionSnapshot": "PAM_SESSION_SNAPSHOT",
}
_SECRETISH = re.compile(r"(key|token|secret|password)", re.I)


def norm_mode(mode: Any) -> Optional[str]:
    m = MODE_ALIASES.get(str(mode or ""), str(mode or ""))
    return m if m in MODES else None


def default_path() -> Path:
    env = os.getenv("PAM_SETTINGS_FILE")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "settings.json"


def local_path(main_path: Optional[Path] = None) -> Path:
    p = Path(main_path) if main_path else default_path()
    return p.with_name(p.stem + ".local.json")


def _get(d: Dict[str, Any], dotted: str) -> Tuple[bool, Any]:
    cur: Any = d
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _set(d: Dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = d
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def _merge(base: Dict[str, Any], over: Dict[str, Any], skip: Tuple[str, ...] = (), prefix: str = "") -> None:
    """Deep-merge `over` into `base`. Lists of rules are concatenated; scalars replaced."""
    for k, v in over.items():
        dotted = f"{prefix}{k}"
        if dotted in skip:
            continue
        if isinstance(v, dict) and isinstance(base.get(k), dict) and k != "hooks":
            _merge(base[k], v, skip, f"{dotted}.")
        elif isinstance(v, list) and isinstance(base.get(k), list) and k in ("allow", "ask", "deny"):
            base[k] = base[k] + [x for x in v if x not in base[k]]
        else:
            base[k] = copy.deepcopy(v)


def _coerce(raw: str, like: Any) -> Any:
    if isinstance(like, bool):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    if isinstance(like, (int, float)):
        try:
            return type(like)(float(raw))
        except ValueError:
            return like
    return raw


class Settings:
    def __init__(self, data: Dict[str, Any], sources: List[str], problems: List[str]):
        self.data, self.sources, self.problems = data, sources, problems

    def get(self, dotted: str, default: Any = None) -> Any:
        ok, v = _get(self.data, dotted)
        return v if ok else default

    @property
    def locked(self) -> List[str]:
        return list(self.data.get("locked") or [])

    def default_mode(self) -> str:
        m = norm_mode(self.get("permissions.defaultMode")) or "default"
        return "default" if m == "autonomous" and not self.autonomous_allowed() else m

    def autonomous_allowed(self) -> bool:
        return not bool(self.get("permissions.disableAutonomousMode"))

    def describe(self) -> Dict[str, Any]:
        return {"sources": self.sources, "problems": self.problems, "settings": self.data,
                "locked": self.locked, "modes": list(MODES), "defaultMode": self.default_mode(),
                "autonomousAllowed": self.autonomous_allowed()}


def _read(path: Path, problems: List[str]) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception as e:
        problems.append(f"{path.name} could not be read ({e}); ignored")
        return None
    if not isinstance(data, dict):
        problems.append(f"{path.name} must be a JSON object; ignored")
        return None
    for k in data:
        if k not in BUILTIN:
            problems.append(f"{path.name}: unknown key `{k}` ignored")
    return {k: v for k, v in data.items() if k in BUILTIN}


def validate(data: Dict[str, Any]) -> List[str]:
    """Problems in one settings object (used by load and by `trippilot settings set`)."""
    out = []
    perms = data.get("permissions", {})
    if not isinstance(perms, dict):
        return ["`permissions` must be an object"]
    if "defaultMode" in perms and not norm_mode(perms["defaultMode"]):
        out.append(f"permissions.defaultMode must be one of {', '.join(MODES)}")
    for k in ("allow", "ask", "deny"):
        if k in perms and not isinstance(perms[k], list):
            out.append(f"permissions.{k} must be a list")
    for k, v in (data.get("context") or {}).items():
        if k not in BUILTIN["context"]:
            out.append(f"context.{k} is not a known setting ({', '.join(BUILTIN['context'])})")
        elif not isinstance(v, int) or isinstance(v, bool) or v < 0:
            out.append(f"context.{k} must be a whole number ≥ 0 (0 = off)")
    if "outputStyle" in data and not isinstance(data["outputStyle"], str):
        out.append("outputStyle must be a style name")
    for k, v in (data.get("budgets") or {}).items():
        if k not in BUILTIN["budgets"]:
            out.append(f"budgets.{k} is not a known budget ({', '.join(BUILTIN['budgets'])})")
        elif not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            out.append(f"budgets.{k} must be a number ≥ 0 (0 = no limit)")
    fb = data.get("fallbackModels")
    if fb is not None and (not isinstance(fb, list) or not all(isinstance(x, str) and "/" in x for x in fb)):
        out.append("fallbackModels must be a list of \"provider/model\"")
    m = data.get("model")
    if m is not None and (not isinstance(m, str) or "/" not in m):
        out.append("model must be \"provider/model\"")
    for k, v in (data.get("env") or {}).items():
        if _SECRETISH.search(k):
            out.append(f"env.{k} looks like a secret: put it in .env, not a settings file")
    if not isinstance(data.get("locked", []), list):
        out.append("`locked` must be a list of setting keys")
    return out


def load(path: Optional[Path] = None) -> Settings:
    p = Path(path) if path else default_path()
    problems: List[str] = []
    data = copy.deepcopy(BUILTIN)
    sources = ["built-in"]
    team = _read(p, problems)
    if team is not None:
        bad = validate(team)
        problems += [f"{p.name}: {b}" for b in bad]
        if not bad:
            _merge(data, team)
            sources.append(p.name)
    locked = tuple(str(k) for k in data.get("locked") or [])
    lp = local_path(p)
    local = _read(lp, problems)
    if local is not None:
        local.pop("locked", None)  # only the team file locks keys
        bad = validate(local)
        problems += [f"{lp.name}: {b}" for b in bad]
        if not bad:
            for k in locked:
                if _get(local, k)[0]:
                    problems.append(f"{lp.name}: `{k}` is locked in {p.name}; local value ignored")
            _merge(data, local, skip=locked)
            sources.append(lp.name)
    for dotted, env in ENV_KEYS.items():
        raw = os.getenv(env)
        if raw is None or raw == "":
            continue
        if dotted in locked:
            problems.append(f"{env} ignored: `{dotted}` is locked in {p.name}")
            continue
        _set(data, dotted, _coerce(raw, _get(BUILTIN, dotted)[1]))
    if os.getenv("PAM_PROVIDER") and "model" not in locked:
        data["model"] = f"{os.getenv('PAM_PROVIDER')}/{os.getenv('PAM_MODEL') or data['model'].split('/', 1)[1]}"
    if not norm_mode(data["permissions"].get("defaultMode")):
        data["permissions"]["defaultMode"] = "default"
    return Settings(data, sources, problems)


def apply_env(s: Settings) -> None:
    """settings.env → process env, without overriding what's already set."""
    for k, v in (s.get("env") or {}).items():
        if not _SECRETISH.search(k):
            os.environ.setdefault(str(k), str(v))


_SETTINGS: Optional[Settings] = None


def live() -> Settings:
    """The current settings files (not a chat's snapshot)."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = load()
        apply_env(_SETTINGS)
        for m in _SETTINGS.problems:
            print(f"[settings] {m}")
    return _SETTINGS


def current() -> Settings:
    """Settings for the running chat: its frozen snapshot if one is active, else live."""
    from .snapshot import active
    snap = active.get()
    if snap is not None:
        return Settings(snap.settings, [f"snapshot {snap.id}"], [])
    return live()


def get(dotted: str, default: Any = None) -> Any:
    return current().get(dotted, default)


def reload() -> Settings:
    global _SETTINGS
    _SETTINGS = None
    return live()


def default_model() -> Tuple[str, str]:
    provider, _, model = str(live().get("model") or BUILTIN["model"]).partition("/")
    return provider, model


# ---- editing (CLI / admin API) -------------------------------------------------------
def _parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def set_key(dotted: str, raw: str, local: bool = False, path: Optional[Path] = None) -> Tuple[bool, str]:
    top = dotted.split(".", 1)[0]
    if top not in BUILTIN:
        return False, f"Unknown setting `{top}`. Known: {', '.join(BUILTIN)}"
    p = Path(path) if path else default_path()
    target = local_path(p) if local else p
    if local and dotted in load(p).locked:
        return False, f"`{dotted}` is locked in {p.name}; change it there."
    try:
        data = json.loads(target.read_text()) if target.exists() else {}
    except Exception as e:
        return False, f"{target.name} could not be read ({e})"
    value = _parse_value(raw)
    if dotted == "permissions.defaultMode":
        value = norm_mode(value) or value
    _set(data, dotted, value)
    bad = validate(data)
    if bad:
        return False, "; ".join(bad)
    target.write_text(json.dumps(data, indent=2) + "\n")
    reload()
    return True, f"Set {dotted} = {json.dumps(value)} in {target.name}. New chats use it."


def unset_key(dotted: str, local: bool = False, path: Optional[Path] = None) -> Tuple[bool, str]:
    p = Path(path) if path else default_path()
    target = local_path(p) if local else p
    try:
        data = json.loads(target.read_text()) if target.exists() else {}
    except Exception as e:
        return False, f"{target.name} could not be read ({e})"
    parts = dotted.split(".")
    cur = data
    for part in parts[:-1]:
        cur = cur.get(part) if isinstance(cur, dict) else None
    if not isinstance(cur, dict) or parts[-1] not in cur:
        return False, f"`{dotted}` isn't set in {target.name}."
    del cur[parts[-1]]
    target.write_text(json.dumps(data, indent=2) + "\n")
    reload()
    return True, f"Removed {dotted} from {target.name}; the earlier scope's value applies."


def num(dotted: str) -> float:
    """A numeric setting for the running chat. A PAM_* env var still wins (deploy override)
    unless the key is locked."""
    env = ENV_KEYS.get(dotted)
    raw = os.getenv(env) if env else None
    if raw not in (None, "") and dotted not in live().locked:
        try:
            return float(raw)
        except ValueError:
            pass
    try:
        return float(get(dotted, _get(BUILTIN, dotted)[1]))
    except (TypeError, ValueError):
        return float(_get(BUILTIN, dotted)[1])


def read_file(local: bool = False, path: Optional[Path] = None) -> str:
    p = Path(path) if path else default_path()
    target = local_path(p) if local else p
    return target.read_text() if target.exists() else "{}\n"


def write_file(text: str, local: bool = False, path: Optional[Path] = None) -> Tuple[bool, str]:
    """Replace settings.json (or the local file) after checking it."""
    p = Path(path) if path else default_path()
    target = local_path(p) if local else p
    try:
        data = json.loads(text)
    except ValueError as e:
        return False, f"Not valid JSON ({e}); nothing saved."
    if not isinstance(data, dict):
        return False, "Settings must be a JSON object; nothing saved."
    bad = [f"unknown key `{k}`" for k in data if k not in BUILTIN] + validate(data)
    if local:
        bad += [f"`{k}` is locked in {p.name}" for k in load(p).locked if _get(data, k)[0]]
        if "locked" in data:
            bad.append("only settings.json can lock keys")
    if bad:
        return False, "; ".join(bad) + "; nothing saved."
    target.write_text(json.dumps(data, indent=2) + "\n")
    reload()
    return True, f"Saved {target.name}. New chats use it (`/refresh` moves an open chat)."
