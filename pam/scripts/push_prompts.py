"""Create/update TripPilot prompts in Langfuse Prompt Management.

Usage: /tmp/pamvenv/bin/python pam/scripts/push_prompts.py
Keys come from pam/backend/.env (LANGFUSE_PUBLIC_KEY/SECRET_KEY/HOST).
Prompts are text type, label `production`, model settings in `config`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # pam/
sys.path.insert(0, str(ROOT / "backend"))

# keys live in backend/.env (never printed)
_env = ROOT / "backend" / ".env"
if _env.exists():
    for line in _env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def main() -> None:
    from langfuse import Langfuse
    from agent.lf_prompts import PROMPT_DEFS

    lf = Langfuse(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
        host=os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL")
        or "https://cloud.langfuse.com",
    )
    for name, spec in PROMPT_DEFS.items():
        p = lf.create_prompt(name=name, prompt=spec["fallback"], type="text",
                             labels=["production"],
                             config=spec["config"],
                             commit_message="TripPilot Phase 5 seed")
        print(f"{name}: version {p.version} (production)")
    lf.flush()


if __name__ == "__main__":
    main()
