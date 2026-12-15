"""Long-term memory (harness catalog: Long-term memory, Memory hygiene).

Lasting facts about the user ("vegetarian", "home city Pune", "travels with two kids")
kept across chats in memories/<user>.json (git-ignored). The agent adds facts with the
`remember` tool; the user views, edits and deletes them (/memory, /remember, /forget,
/api/memory). The current facts are added to every run, so a deleted fact stops
being used on the next message.

Hygiene: secrets are masked before saving, near-duplicates are merged, facts expire
after PAM_MEMORY_TTL_DAYS (default 365), at most MAX_FACTS are kept (oldest go first),
and the whole store can be exported or purged.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent / "memories"
MAX_FACTS = 40
MAX_FACT_CHARS = 200
_LOCK = threading.Lock()

MEMORY_RULE = """LONG-TERM MEMORY:
"What I remember about you" in the context line (when present) lists lasting facts about the
user from earlier chats. Use them without asking again. When the user states a lasting preference or
fact (home city, diet, budget style, who they travel with, accessibility needs) or asks you
to remember something, call remember with one short fact. Don't remember one-off trip details,
and never store card numbers, IDs or passwords."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", s.lower()).strip()


class MemoryStore:
    def __init__(self, user: str = "demo-user", root: Optional[Path] = None):
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", user or "demo-user")[:64]
        self.path = (root or Path(os.getenv("PAM_MEMORY_DIR", "") or ROOT)) / f"{safe}.json"

    # ---- storage
    def _load(self) -> List[Dict[str, Any]]:
        try:
            facts = json.loads(self.path.read_text()).get("facts", [])
        except FileNotFoundError:
            return []
        except Exception as e:
            print(f"[memory] unreadable {self.path.name}: {e}")
            return []
        ttl = int(os.getenv("PAM_MEMORY_TTL_DAYS", "365") or 0)
        if ttl:
            cutoff = (_now() - timedelta(days=ttl)).isoformat()
            facts = [f for f in facts if str(f.get("updated", f.get("saved", ""))) >= cutoff]
        return facts

    def _save(self, facts: List[Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"facts": facts[-MAX_FACTS:]}, indent=1, ensure_ascii=False))
        tmp.replace(self.path)

    # ---- API
    def list(self) -> List[Dict[str, Any]]:
        with _LOCK:
            return self._load()

    def add(self, text: str, source: str = "user") -> Dict[str, Any]:
        """Returns {"fact": ..., "status": "added" | "updated" | "duplicate" | "empty"}."""
        from .guardrails import mask_input
        text, _ = mask_input(" ".join(str(text or "").split()))
        text = text[:MAX_FACT_CHARS]
        if not _norm(text):
            return {"fact": None, "status": "empty"}
        with _LOCK:
            facts = self._load()
            for f in facts:
                ratio = difflib.SequenceMatcher(None, _norm(f["text"]), _norm(text)).ratio()
                if ratio >= 0.92:
                    return {"fact": f, "status": "duplicate"}
                if ratio >= 0.75:  # same fact, reworded: keep the newer wording
                    f.update(text=text, updated=_now().isoformat(), source=source)
                    self._save(facts)
                    return {"fact": f, "status": "updated"}
            fact = {"id": uuid.uuid4().hex[:6], "text": text, "saved": _now().isoformat(),
                    "updated": _now().isoformat(), "source": source}
            facts.append(fact)
            self._save(facts)
            return {"fact": fact, "status": "added"}

    def update(self, fid: str, text: str) -> Optional[Dict[str, Any]]:
        from .guardrails import mask_input
        text, _ = mask_input(" ".join(str(text or "").split()))
        with _LOCK:
            facts = self._load()
            for f in facts:
                if f["id"] == fid and _norm(text):
                    f.update(text=text[:MAX_FACT_CHARS], updated=_now().isoformat())
                    self._save(facts)
                    return f
        return None

    def delete(self, fid: str) -> bool:
        with _LOCK:
            facts = self._load()
            kept = [f for f in facts if f["id"] != fid]
            if len(kept) != len(facts):
                self._save(kept)
                return True
        return False

    def forget(self, query: str) -> List[Dict[str, Any]]:
        """Delete by id, or every fact whose text contains the query (case-insensitive)."""
        q = query.strip().lower()
        if not q:
            return []
        with _LOCK:
            facts = self._load()
            gone = [f for f in facts if f["id"] == q or q in f["text"].lower()]
            if gone:
                self._save([f for f in facts if f not in gone])
            return gone

    def purge(self) -> int:
        with _LOCK:
            n = len(self._load())
            if self.path.exists():
                self.path.unlink()
            return n

    def export_markdown(self) -> str:
        facts = self.list()
        lines = ["# What TripPilot remembers", ""]
        lines += [f"- {f['text']} (saved {f['saved'][:10]}, id {f['id']})" for f in facts] or ["- (nothing)"]
        return "\n".join(lines) + "\n"

    def prompt_block(self) -> str:
        facts = self.list()
        if not facts:
            return ""
        return "[What I remember about you]\n" + "\n".join(f"- {f['text']}" for f in facts)


def store(user: str = "demo-user") -> MemoryStore:
    return MemoryStore(user)


def make_remember_tool(user: str = "demo-user"):
    from langchain_core.tools import tool

    @tool("remember")
    def remember(fact: str) -> str:
        """Save ONE lasting fact about the user for future chats (e.g. "Vegetarian",
        "Home city: Pune", "Travels with two kids under 10"). Not for one-off trip details."""
        r = store(user).add(fact, source="agent")
        if r["status"] == "empty":
            return "Nothing saved: the fact was empty."
        if r["status"] == "duplicate":
            return f"Already remembered: {r['fact']['text']}"
        return f"Saved to memory: {r['fact']['text']} (the user can see and delete it with /memory)."

    return remember
