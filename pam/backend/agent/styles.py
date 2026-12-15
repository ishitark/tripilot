"""Output styles (harness catalog: Layered system prompt → output-style layer).

The style named by settings.json `outputStyle` is added to the main system prompt,
after the answer-style contract the UI relies on (so a style changes tone and
length, never the place chips or day cards). Built-in: default, concise, detailed.
Custom styles: output-styles/<name>.md (PAM_STYLES_DIR), optional frontmatter with
`description`; the body is the instruction.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent

BUILTIN: Dict[str, Tuple[str, str]] = {
    "default": ("TripPilot's normal answers", ""),
    "concise": ("Short answers: the plan, the budget, nothing extra",
                "Keep answers short. Give the day plan and the budget table, then stop. One line per "
                "place, no introductions, no closing offers. Skip tips unless asked."),
    "detailed": ("Fuller answers with reasons, timings and alternatives",
                 "Give fuller answers: why each place made the cut, best time of day to go, how long to "
                 "spend, one alternative per day for bad weather, and practical notes on getting around."),
}
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def styles_dir() -> Path:
    env = os.getenv("PAM_STYLES_DIR")
    return Path(env) if env else BASE / "output-styles"


def _read(path: Path) -> Tuple[str, str]:
    text = path.read_text()
    desc = ""
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if m:
        d = re.search(r"^description:\s*(.+)$", m.group(1), re.M)
        desc, text = (d.group(1).strip().strip('"') if d else ""), m.group(2)
    return desc, text.strip()


def available() -> Dict[str, str]:
    """name → description."""
    out = {k: v[0] for k, v in BUILTIN.items()}
    d = styles_dir()
    if d.exists():
        for f in sorted(d.glob("*.md")):
            if _NAME.match(f.stem):
                out[f.stem] = _read(f)[0] or "custom style"
    return out


def instruction(name: Optional[str]) -> Optional[str]:
    """The style's text ("" for default), or None when the style doesn't exist."""
    name = (name or "default").strip()
    f = styles_dir() / f"{name}.md"
    if _NAME.match(name) and f.exists():
        return _read(f)[1]
    if name in BUILTIN:
        return BUILTIN[name][1]
    return None
