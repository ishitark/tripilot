"""Session snapshot (harness catalog: Session snapshot).

On its first message a chat is bound to a snapshot of the config in force:
settings, permission rules, hooks, the final system prompts (with AGENTS.md),
the tool list and descriptions, Markdown agents, MCP servers and a copy of the
skills. Later edits apply to new chats; an existing chat keeps its snapshot
until the user refreshes it (`/refresh`, `trippilot session refresh`).

Snapshots are content-addressed: identical config → same id, so chats started
under the same config share one record and one compiled graph. Stored as
<dir>/<id>.json plus <dir>/<id>/skills/ (PAM_SNAPSHOT_DIR, default
data/snapshots). Secrets are never in a snapshot: settings files hold none,
and MCP headers keep their ${ENV} references.

Live even inside a frozen chat: always-allow grants (the user's own answers),
tool code, MCP tool schemas, the user's memory facts, and PAM_* env overrides.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import shutil
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

BASE = Path(__file__).resolve().parent.parent


@dataclass
class Snapshot:
    id: str
    created_at: str
    settings: Dict[str, Any]
    permissions: Dict[str, Any]
    hooks: Dict[str, Any]
    prompts: Dict[str, str]
    prompt_versions: Dict[str, Any]
    tools: Dict[str, str]                 # name → description
    md_agents: List[Dict[str, Any]]
    mcp_servers: List[str]
    skills: Dict[str, str] = field(default_factory=dict)  # name → content hash

    @property
    def skills_root(self) -> Path:
        return root() / self.id / "skills"

    def summary(self) -> Dict[str, Any]:
        return {"id": self.id, "created_at": self.created_at,
                "model": self.settings.get("model"),
                "defaultMode": (self.settings.get("permissions") or {}).get("defaultMode"),
                "prompt_versions": self.prompt_versions, "tools": len(self.tools),
                "skills": sorted(self.skills), "agents": [a["name"] for a in self.md_agents],
                "mcp_servers": self.mcp_servers,
                "hooks": sum(len(g.get("hooks", [])) for gs in (self.hooks.get("hooks") or {}).values()
                             for g in gs if isinstance(g, dict))}


active: contextvars.ContextVar[Optional[Snapshot]] = contextvars.ContextVar("pam_snapshot", default=None)


@contextmanager
def use(snap: Optional[Snapshot]) -> Iterator[None]:
    tok = active.set(snap)
    try:
        yield
    finally:
        active.reset(tok)


def root() -> Path:
    env = os.getenv("PAM_SNAPSHOT_DIR")
    return Path(env) if env else BASE / "data" / "snapshots"


def _skill_hashes(skills_dir: Path) -> Dict[str, str]:
    out = {}
    if not skills_dir.exists():
        return out
    for d in sorted(p for p in skills_dir.iterdir() if (p / "SKILL.md").exists()):
        h = hashlib.sha256()
        for f in sorted(x for x in d.rglob("*") if x.is_file()):
            h.update(str(f.relative_to(d)).encode())
            h.update(f.read_bytes())
        out[d.name] = h.hexdigest()[:12]
    return out


def freeze(settings: Dict[str, Any], permissions: Dict[str, Any], hooks: Dict[str, Any],
           prompts: Dict[str, str], prompt_versions: Dict[str, Any], tools: Dict[str, str],
           md_agents: List[Dict[str, Any]], mcp_servers: List[str], skills_dir: Path) -> Snapshot:
    """Snapshot the given config (reusing the stored one when nothing changed)."""
    body = {"settings": settings, "permissions": permissions, "hooks": hooks, "prompts": prompts,
            "prompt_versions": prompt_versions, "tools": tools, "md_agents": md_agents,
            "mcp_servers": sorted(mcp_servers), "skills": _skill_hashes(skills_dir)}
    sid = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:12]
    have = load(sid)
    if have is not None:
        return have
    snap = Snapshot(id=sid, created_at=time.strftime("%Y-%m-%dT%H:%M:%S"), **body)
    d = root()
    d.mkdir(parents=True, exist_ok=True)
    if skills_dir.exists():
        shutil.copytree(skills_dir, snap.skills_root, dirs_exist_ok=True,
                        ignore=lambda _d, names: [n for n in names if n.startswith(".")])
    tmp = d / f".{sid}.json.tmp"
    tmp.write_text(json.dumps(asdict(snap), indent=1, default=str))
    tmp.replace(d / f"{sid}.json")
    _CACHE[sid] = snap
    return snap


_CACHE: Dict[str, Snapshot] = {}


def load(sid: str) -> Optional[Snapshot]:
    if not sid:
        return None
    if sid in _CACHE:
        return _CACHE[sid]
    f = root() / f"{sid}.json"
    try:
        snap = Snapshot(**json.loads(f.read_text()))
    except FileNotFoundError:
        return None
    except Exception as e:
        print(f"[snapshot] {f.name} unreadable: {e}")
        return None
    _CACHE[sid] = snap
    return snap


def diff(old: Snapshot, new: Snapshot) -> List[str]:
    """What changed between two snapshots, in plain words (for /refresh and the CLI)."""
    out = []
    if old.settings != new.settings:
        keys = sorted(k for k in set(old.settings) | set(new.settings)
                      if old.settings.get(k) != new.settings.get(k))
        out.append("settings: " + ", ".join(keys))
    if old.permissions != new.permissions:
        out.append("permission rules")
    if old.hooks != new.hooks:
        out.append("hooks")
    changed = sorted(k for k in set(old.prompts) | set(new.prompts) if old.prompts.get(k) != new.prompts.get(k))
    if changed:
        out.append("prompts: " + ", ".join(changed))
    added = sorted(set(new.tools) - set(old.tools))
    gone = sorted(set(old.tools) - set(new.tools))
    edited = sorted(n for n in set(old.tools) & set(new.tools) if old.tools[n] != new.tools[n])
    for label, names in (("new tools", added), ("removed tools", gone), ("edited tools", edited)):
        if names:
            out.append(f"{label}: " + ", ".join(names))
    if old.md_agents != new.md_agents:
        out.append("agents: " + ", ".join(sorted({a["name"] for a in old.md_agents + new.md_agents})))
    if old.mcp_servers != new.mcp_servers:
        out.append("MCP servers")
    sk = sorted(k for k in set(old.skills) | set(new.skills) if old.skills.get(k) != new.skills.get(k))
    if sk:
        out.append("skills: " + ", ".join(sk))
    return out
