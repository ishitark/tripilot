"""Agent Skills catalog + validation (harness catalog: Agent Skills spec, Bad extension).

Skills live in skills/<name>/SKILL.md (Agent Skills spec: YAML frontmatter with
`name` and `description`, optional `license`, `allowed-tools`, `metadata`, plus
`references/` and `assets/`). Deep Agents' SkillsMiddleware loads them into the
agent through the read-only /skills/ route (see agent/factory.py); this module
validates the files, lists them for /api/skills and /help, and turns
`/skill-name args` into a request that tells the agent to use that skill.

Instruction files: memory/AGENTS.md (CLAUDE.md is read as an alias), loaded by
Deep Agents' MemoryMiddleware through the read-only /memory/ route.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent
SKILLS_DIR = BASE / "skills"


def skills_dir() -> Path:
    """Where skills live (PAM_SKILLS_DIR overrides; tests use a temp copy). Inside a chat
    with a session snapshot: that snapshot's frozen copy."""
    import os
    from .snapshot import active
    snap = active.get()
    if snap is not None and snap.skills_root.exists():
        return snap.skills_root
    return live_skills_dir()


def live_skills_dir() -> Path:
    import os
    env = os.getenv("PAM_SKILLS_DIR")
    return Path(env) if env else SKILLS_DIR
MEMORY_DIR = BASE / "memory"
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)
KNOWN_KEYS = {"name", "description", "license", "allowed-tools", "allowed_tools", "metadata", "compatibility"}


@dataclass
class Skill:
    name: str
    description: str
    path: Path
    body: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    files: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> Dict[str, Any]:
        return {"id": self.name, "name": self.name, "title": self.name, "description": self.description,
                "path": f"/skills/{self.name}/SKILL.md", "files": self.files,
                "metadata": self.metadata, "warnings": self.warnings,
                "preview": self.description[:300]}


def parse_skill(path: Path) -> Tuple[Optional[Skill], List[str]]:
    """Parse one SKILL.md. Returns (skill or None, problems). Invalid → None (skipped)."""
    import yaml
    rel = f"skills/{path.parent.name}/SKILL.md"
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as e:
        return None, [f"{rel}: cannot read ({e})"]
    m = _FRONT.match(text)
    if not m:
        return None, [f"{rel}: missing YAML frontmatter (--- name/description ---)"]
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception as e:
        return None, [f"{rel}: frontmatter is not valid YAML ({str(e).splitlines()[0]})"]
    if not isinstance(meta, dict):
        return None, [f"{rel}: frontmatter must be a mapping"]
    probs: List[str] = []
    name, desc = str(meta.get("name", "")).strip(), str(meta.get("description", "")).strip()
    if not name:
        probs.append(f"{rel}: `name` is required")
    elif not _NAME.match(name) or len(name) > 64:
        probs.append(f"{rel}: `name` must be lowercase letters, digits and hyphens (max 64)")
    elif name != path.parent.name:
        probs.append(f"{rel}: `name` ({name}) must match its folder ({path.parent.name})")
    if not desc:
        probs.append(f"{rel}: `description` is required")
    elif len(desc) > 1024:
        probs.append(f"{rel}: `description` is longer than 1024 characters")
    if probs:
        return None, probs
    skill = Skill(name=name, description=desc, path=path, body=m.group(2).strip(),
                  metadata=meta.get("metadata") or {})
    unknown = sorted(set(meta) - KNOWN_KEYS)
    if unknown:  # kept as metadata, reported, never silently dropped
        skill.metadata = {**skill.metadata, **{k: meta[k] for k in unknown}}
        skill.warnings.append(f"unknown frontmatter kept as metadata: {', '.join(unknown)}")
    if (path.parent / "scripts").exists():
        skill.warnings.append("scripts/ disabled: requires code-exec (TripPilot has no shell)")
    skill.files = sorted(str(p.relative_to(path.parent)) for p in path.parent.rglob("*")
                         if p.is_file() and p.name != "SKILL.md")
    return skill, []


def load_catalog(root: Optional[Path] = None) -> Tuple[List[Skill], List[str]]:
    root = root or skills_dir()
    skills, problems = [], []
    if not root.exists():
        return skills, problems
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        f = d / "SKILL.md"
        if not f.exists():
            problems.append(f"skills/{d.name}/: no SKILL.md (skipped)")
            continue
        s, probs = parse_skill(f)
        problems += probs
        if s:
            skills.append(s)
    for stray in sorted(root.glob("*.md")):
        problems.append(f"skills/{stray.name}: flat skill files aren't loaded; use skills/<name>/SKILL.md")
    return skills, problems


def instruction_sources(root: Optional[Path] = None) -> List[str]:
    """Backend paths of instruction files that exist (AGENTS.md first, CLAUDE.md alias)."""
    root = root or MEMORY_DIR
    return [f"/memory/{n}" for n in INSTRUCTION_FILES if (root / n).exists()]


def invocation(message: str, skills: List[Skill]) -> Optional[str]:
    """`/family-trip 4 days in Ooty` → a request that tells the agent to use that skill."""
    m = re.match(r"^\s*/([a-z0-9-]+)(?:\s+(.*))?$", message or "", re.S)
    if not m:
        return None
    skill = next((s for s in skills if s.name == m.group(1)), None)
    if skill is None:
        return None
    ask = (m.group(2) or "").strip() or f"Help me with a trip using the {skill.name} skill."
    return (f"{ask}\n\n(Use the `{skill.name}` skill: read /skills/{skill.name}/SKILL.md first and follow it. "
            f"It covers: {skill.description})")
