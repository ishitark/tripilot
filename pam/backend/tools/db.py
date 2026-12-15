"""SQLite store for trips, versions and reminders. File: pam/backend/trips.db."""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Optional
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "trips.db"


def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db(path=None):
    db = Path(path) if path else DB_PATH
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS trips(
      id TEXT PRIMARY KEY, title TEXT, destination TEXT, start_date TEXT,
      days INTEGER, budget REAL, people INTEGER, plan TEXT DEFAULT '',
      items TEXT DEFAULT '[]', packing TEXT DEFAULT '', bookings TEXT DEFAULT '[]',
      created_at TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS trip_versions(
      id INTEGER PRIMARY KEY AUTOINCREMENT, trip_id TEXT, changed_at TEXT, snapshot TEXT);
    CREATE TABLE IF NOT EXISTS reminders(
      id INTEGER PRIMARY KEY AUTOINCREMENT, trip_id TEXT, fire_at TEXT,
      message TEXT, sent INTEGER DEFAULT 0, created_at TEXT);
    CREATE TABLE IF NOT EXISTS threads(
      id TEXT PRIMARY KEY, title TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS messages(
      id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, role TEXT,
      content TEXT DEFAULT '', events TEXT DEFAULT '[]', meta TEXT DEFAULT '{}',
      created_at TEXT, updated_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id);
    CREATE TABLE IF NOT EXISTS thread_trips(
      thread_id TEXT, trip_id TEXT, updated_at TEXT,
      PRIMARY KEY(thread_id, trip_id));
    CREATE TABLE IF NOT EXISTS runs(
      id TEXT PRIMARY KEY, thread_id TEXT, kind TEXT, status TEXT, prompt TEXT,
      source TEXT DEFAULT '', trace_id TEXT DEFAULT '', summary TEXT DEFAULT '',
      created_at TEXT, started_at TEXT, finished_at TEXT);
    CREATE TABLE IF NOT EXISTS schedules(
      id TEXT PRIMARY KEY, cron TEXT, prompt TEXT, thread_id TEXT DEFAULT '',
      enabled INTEGER DEFAULT 1, next_run TEXT, last_run TEXT, created_at TEXT);
    CREATE TABLE IF NOT EXISTS notifications(
      id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, message TEXT, thread_id TEXT,
      run_id TEXT DEFAULT '', read INTEGER DEFAULT 0, created_at TEXT);
    """)
    # Migrations for existing DBs: user-set title (sidebar rename) + archive flag.
    cols = {r[1] for r in con.execute("PRAGMA table_info(threads)").fetchall()}
    if "custom_title" not in cols:
        con.execute("ALTER TABLE threads ADD COLUMN custom_title TEXT")
    if "archived" not in cols:
        con.execute("ALTER TABLE threads ADD COLUMN archived INTEGER DEFAULT 0")
    # Compaction: the chat continues on a fresh checkpointer thread seeded with a summary.
    if "checkpoint_id" not in cols:
        con.execute("ALTER TABLE threads ADD COLUMN checkpoint_id TEXT")
    if "summary" not in cols:
        con.execute("ALTER TABLE threads ADD COLUMN summary TEXT")
    if "mode" not in cols:  # "default" | "plan" (agent/plan_mode.py)
        con.execute("ALTER TABLE threads ADD COLUMN mode TEXT DEFAULT 'default'")
    if "pending_plan" not in cols:  # plan-mode plan waiting for approval
        con.execute("ALTER TABLE threads ADD COLUMN pending_plan TEXT")
    if "mode_set" not in cols:  # 0 = the chat follows settings' defaultMode
        con.execute("ALTER TABLE threads ADD COLUMN mode_set INTEGER DEFAULT 0")
        con.execute("UPDATE threads SET mode_set=1 WHERE mode IS NOT NULL AND mode != 'default'")
    if "snapshot_id" not in cols:  # session snapshot (agent/snapshot.py)
        con.execute("ALTER TABLE threads ADD COLUMN snapshot_id TEXT")
    if "parent_id" not in cols:  # fork / edited message: the chat it branched from, at which message
        con.execute("ALTER TABLE threads ADD COLUMN parent_id TEXT")
        con.execute("ALTER TABLE threads ADD COLUMN parent_turn INTEGER")
    con.commit()
    con.close()


init_db()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = "trip") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def row_to_dict(r) -> dict:
    return dict(r) if r is not None else {}


def insert_trip(**kw) -> dict:
    con = _conn()
    kw.setdefault("id", new_id())
    kw.setdefault("created_at", now_iso())
    kw.setdefault("updated_at", now_iso())
    cols = ",".join(kw.keys())
    con.execute(f"INSERT INTO trips({cols}) VALUES({','.join('?' * len(kw))})",
                list(kw.values()))
    con.commit()
    row = con.execute("SELECT * FROM trips WHERE id=?", (kw["id"],)).fetchone()
    con.close()
    return row_to_dict(row)


def get_trip_row(trip_id: str) -> dict:
    con = _conn()
    row = con.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
    con.close()
    return row_to_dict(row)


def list_trip_rows() -> list:
    con = _conn()
    rows = con.execute("SELECT id,title,destination,start_date,days,budget,people,updated_at "
                       "FROM trips ORDER BY updated_at DESC LIMIT 50").fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def update_trip_row(trip_id: str, changes: dict) -> dict:
    con = _conn()
    cur = con.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
    if not cur:
        con.close()
        return {}
    con.execute("INSERT INTO trip_versions(trip_id, changed_at, snapshot) VALUES(?,?,?)",
                (trip_id, now_iso(), json.dumps(dict(cur))))
    allowed = {"title", "destination", "start_date", "days", "budget", "people",
               "plan", "items", "packing", "bookings"}
    sets = {k: v for k, v in changes.items() if k in allowed}
    if sets:
        sets["updated_at"] = now_iso()
        con.execute(f"UPDATE trips SET {','.join(f'{k}=?' for k in sets)} WHERE id=?",
                    (*sets.values(), trip_id))
        con.commit()
    row = con.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
    con.close()
    return row_to_dict(row)


def add_reminder(trip_id: str, fire_at: str, message: str) -> dict:
    con = _conn()
    cur = con.execute("INSERT INTO reminders(trip_id, fire_at, message, created_at) "
                      "VALUES(?,?,?,?)", (trip_id, fire_at, message, now_iso()))
    rid = cur.lastrowid
    con.commit()
    con.close()
    return {"id": rid, "trip_id": trip_id, "fire_at": fire_at}


def due_reminders() -> list:
    con = _conn()
    rows = con.execute("SELECT * FROM reminders WHERE sent=0 AND fire_at<=?",
                       (now_iso(),)).fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def mark_reminder_sent(rid: int):
    con = _conn()
    con.execute("UPDATE reminders SET sent=1 WHERE id=?", (rid,))
    con.commit()
    con.close()


def upsert_thread(tid: str, title: str | None):
    """Touch a thread row. title=None keeps the existing title (used for
    greetings like 'hii' so they never become the permanent sidebar title)."""
    con = _conn()
    if title is None:
        con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at",
                    (tid, "New chat", now_iso()))
    else:
        con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET title=excluded.title, "
                    "updated_at=excluded.updated_at",
                    (tid, title[:80], now_iso()))
    con.commit()
    con.close()


def list_thread_rows() -> list:
    con = _conn()
    rows = con.execute("SELECT id, title, updated_at, custom_title, archived, mode, mode_set, snapshot_id FROM threads "
                       "ORDER BY updated_at DESC LIMIT 50").fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def link_thread_trip(tid: str, trip_id: str):
    """Remember which trip was saved in which chat (sidebar trip identity)."""
    if not tid or not trip_id:
        return
    con = _conn()
    con.execute("INSERT INTO thread_trips(thread_id, trip_id, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(thread_id, trip_id) DO UPDATE SET updated_at=excluded.updated_at",
                (tid, trip_id, now_iso()))
    con.commit()
    con.close()


def thread_trip(tid: str) -> dict | None:
    """Latest saved trip for a chat: destination/dates/budget for the sidebar."""
    con = _conn()
    row = con.execute("SELECT t.destination, t.start_date, t.days, t.budget "
                      "FROM thread_trips lt JOIN trips t ON t.id = lt.trip_id "
                      "WHERE lt.thread_id=? ORDER BY lt.updated_at DESC LIMIT 1",
                      (tid,)).fetchone()
    con.close()
    return row_to_dict(row) if row else None


def trip_threads() -> dict:
    """trip_id → most recent chat it was saved in (Recent trips → open that chat)."""
    con = _conn()
    rows = con.execute("SELECT trip_id, thread_id FROM thread_trips ORDER BY updated_at").fetchall()
    con.close()
    return {r["trip_id"]: r["thread_id"] for r in rows}


def update_thread_meta(tid: str, custom_title: str | None = None,
                       archived: bool | None = None):
    """Sidebar rename / archive. Creates the row if the chat only lived in traces."""
    con = _conn()
    con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO NOTHING", (tid, "New chat", now_iso()))
    if custom_title is not None:
        con.execute("UPDATE threads SET custom_title=? WHERE id=?",
                    (custom_title.strip()[:80] or None, tid))
    if archived is not None:
        con.execute("UPDATE threads SET archived=? WHERE id=?", (1 if archived else 0, tid))
    con.commit()
    con.close()


def thread_checkpoint(tid: str) -> tuple:
    """(checkpointer thread id, summary). A chat that was never compacted uses its own id."""
    con = _conn()
    row = con.execute("SELECT checkpoint_id, summary FROM threads WHERE id=?", (tid,)).fetchone()
    con.close()
    if not row or not row["checkpoint_id"]:
        return tid, ""
    return row["checkpoint_id"], row["summary"] or ""


def set_thread_checkpoint(tid: str, checkpoint_id: str, summary: str):
    con = _conn()
    con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO NOTHING", (tid, "New chat", now_iso()))
    con.execute("UPDATE threads SET checkpoint_id=?, summary=? WHERE id=?",
                (checkpoint_id, summary, tid))
    con.commit()
    con.close()


def thread_mode(tid: str) -> Optional[str]:
    """The mode chosen for this chat, or None when it follows the default mode."""
    con = _conn()
    row = con.execute("SELECT mode, mode_set FROM threads WHERE id=?", (tid,)).fetchone()
    con.close()
    return row["mode"] if row and row["mode_set"] and row["mode"] else None


def set_thread_mode(tid: str, mode: Optional[str]):
    """mode=None: the chat follows the default mode again."""
    con = _conn()
    con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO NOTHING", (tid, "New chat", now_iso()))
    con.execute("UPDATE threads SET mode=?, mode_set=? WHERE id=?", (mode or "default", int(bool(mode)), tid))
    con.commit()
    con.close()


def thread_snapshot(tid: str) -> Optional[str]:
    con = _conn()
    row = con.execute("SELECT snapshot_id FROM threads WHERE id=?", (tid,)).fetchone()
    con.close()
    return row["snapshot_id"] if row and row["snapshot_id"] else None


def set_thread_snapshot(tid: str, snapshot_id: Optional[str]):
    con = _conn()
    con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO NOTHING", (tid, "New chat", now_iso()))
    con.execute("UPDATE threads SET snapshot_id=? WHERE id=?", (snapshot_id, tid))
    con.commit()
    con.close()


def pending_plan(tid: str) -> str:
    con = _conn()
    row = con.execute("SELECT pending_plan FROM threads WHERE id=?", (tid,)).fetchone()
    con.close()
    return (row["pending_plan"] or "") if row else ""


def set_pending_plan(tid: str, plan: str):
    con = _conn()
    con.execute("INSERT INTO threads(id, title, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO NOTHING", (tid, "New chat", now_iso()))
    con.execute("UPDATE threads SET pending_plan=? WHERE id=?", (plan or None, tid))
    con.commit()
    con.close()


# ---- background runs, schedules, notifications (agent/runs.py) ----
def add_run(rid: str, thread_id: str, kind: str, prompt: str, source: str = "") -> None:
    con = _conn()
    con.execute("INSERT INTO runs(id, thread_id, kind, status, prompt, source, created_at) "
                "VALUES(?,?,?,?,?,?,?)", (rid, thread_id, kind, "queued", prompt, source, now_iso()))
    con.commit()
    con.close()


def update_run(rid: str, **kw) -> None:
    if not kw:
        return
    cols = ", ".join(f"{k}=?" for k in kw)
    con = _conn()
    con.execute(f"UPDATE runs SET {cols} WHERE id=?", (*kw.values(), rid))
    con.commit()
    con.close()


def get_run(rid: str) -> dict | None:
    con = _conn()
    r = con.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    con.close()
    return row_to_dict(r) if r else None


def list_runs(limit: int = 50) -> list:
    con = _conn()
    rows = con.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def add_schedule(sid: str, cron: str, prompt: str, thread_id: str, next_run: str) -> None:
    con = _conn()
    con.execute("INSERT INTO schedules(id, cron, prompt, thread_id, enabled, next_run, created_at) "
                "VALUES(?,?,?,?,1,?,?)", (sid, cron, prompt, thread_id, next_run, now_iso()))
    con.commit()
    con.close()


def list_schedules() -> list:
    con = _conn()
    rows = con.execute("SELECT * FROM schedules ORDER BY created_at").fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def update_schedule(sid: str, **kw) -> None:
    cols = ", ".join(f"{k}=?" for k in kw)
    con = _conn()
    con.execute(f"UPDATE schedules SET {cols} WHERE id=?", (*kw.values(), sid))
    con.commit()
    con.close()


def delete_schedule(sid: str) -> bool:
    con = _conn()
    n = con.execute("DELETE FROM schedules WHERE id=?", (sid,)).rowcount
    con.commit()
    con.close()
    return n > 0


def add_notification(kind: str, message: str, thread_id: str, run_id: str = "") -> int:
    con = _conn()
    cur = con.execute("INSERT INTO notifications(kind, message, thread_id, run_id, created_at) "
                      "VALUES(?,?,?,?,?)", (kind, message, thread_id, run_id, now_iso()))
    con.commit()
    nid = int(cur.lastrowid)
    con.close()
    return nid


def list_notifications(unread_only: bool = False, limit: int = 30) -> list:
    con = _conn()
    q = "SELECT * FROM notifications" + (" WHERE read=0" if unread_only else "") + " ORDER BY id DESC LIMIT ?"
    rows = con.execute(q, (limit,)).fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


def mark_notifications_read(ids: list | None = None) -> None:
    con = _conn()
    if ids:
        con.execute(f"UPDATE notifications SET read=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
    else:
        con.execute("UPDATE notifications SET read=1")
    con.commit()
    con.close()


def delete_thread_row(tid: str):
    con = _conn()
    con.execute("DELETE FROM threads WHERE id=?", (tid,))
    con.commit()
    con.close()


def unlink_thread_trips(tid: str):
    con = _conn()
    try:
        con.execute("DELETE FROM thread_trips WHERE thread_id=?", (tid,))
        con.commit()
    except Exception:
        pass
    con.close()


# ---- chat transcript: every turn as the user saw it (text + activity events) ----

def add_message(tid: str, role: str, content: str = "", events: list | None = None,
                meta: dict | None = None) -> int:
    con = _conn()
    cur = con.execute(
        "INSERT INTO messages(thread_id, role, content, events, meta, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (tid, role, content, json.dumps(events or []), json.dumps(meta or {}), now_iso(), now_iso()))
    con.commit()
    mid = int(cur.lastrowid)
    con.close()
    return mid


def update_message(mid: int, content: str | None = None, events: list | None = None,
                   meta: dict | None = None):
    sets, vals = ["updated_at=?"], [now_iso()]
    if content is not None:
        sets.append("content=?"); vals.append(content)
    if events is not None:
        sets.append("events=?"); vals.append(json.dumps(events))
    if meta is not None:
        sets.append("meta=?"); vals.append(json.dumps(meta))
    con = _conn()
    con.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", (*vals, mid))
    con.commit()
    con.close()


def _msg_row(r) -> dict:
    d = row_to_dict(r)
    for k, empty in (("events", []), ("meta", {})):
        try:
            d[k] = json.loads(d.get(k) or "null") or empty
        except Exception:
            d[k] = empty
    return d


def list_messages(tid: str, limit: int = 200) -> list:
    con = _conn()
    rows = con.execute("SELECT * FROM (SELECT * FROM messages WHERE thread_id=? "
                       "ORDER BY id DESC LIMIT ?) ORDER BY id", (tid, limit)).fetchall()
    con.close()
    return [_msg_row(r) for r in rows]


def last_message(tid: str, role: str) -> dict | None:
    con = _conn()
    r = con.execute("SELECT * FROM messages WHERE thread_id=? AND role=? ORDER BY id DESC LIMIT 1",
                    (tid, role)).fetchone()
    con.close()
    return _msg_row(r) if r else None


def first_user_message(tid: str) -> str:
    con = _conn()
    rows = con.execute("SELECT content FROM messages WHERE thread_id=? AND role='user' "
                       "ORDER BY id LIMIT 5", (tid,)).fetchall()
    con.close()
    return next((r["content"] for r in rows if (r["content"] or "").strip()), "")


def message_thread_ids() -> list:
    con = _conn()
    rows = con.execute("SELECT thread_id, MAX(updated_at) AS at FROM messages "
                       "GROUP BY thread_id ORDER BY at DESC LIMIT 50").fetchall()
    con.close()
    return [(r["thread_id"], r["at"]) for r in rows]


def delete_messages_from(tid: str, from_id: int) -> int:
    """Rewind: drop this message and everything after it in the chat."""
    con = _conn()
    n = con.execute("DELETE FROM messages WHERE thread_id=? AND id>=?", (tid, from_id)).rowcount
    con.commit()
    con.close()
    return n


def copy_messages(src: list, dst_tid: str) -> None:
    """Fork: append transcript rows (as returned by list_messages) to another chat."""
    con = _conn()
    for m in src:
        con.execute("INSERT INTO messages(thread_id, role, content, events, meta, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (dst_tid, m["role"], m.get("content") or "", json.dumps(m.get("events") or []),
                     json.dumps(m.get("meta") or {}), m.get("created_at") or now_iso(), now_iso()))
    con.commit()
    con.close()


def search_messages(q: str, limit: int = 30) -> list:
    """Chats whose transcript or title mentions q: [{thread_id, snippet, at}] newest first."""
    like = f"%{q}%"
    con = _conn()
    rows = con.execute(
        "SELECT m.thread_id AS thread_id, m.content AS content, MAX(m.updated_at) AS at "
        "FROM messages m WHERE m.content LIKE ? GROUP BY m.thread_id "
        "UNION SELECT t.id, COALESCE(t.custom_title, t.title), t.updated_at FROM threads t "
        "WHERE COALESCE(t.custom_title, t.title) LIKE ? ORDER BY at DESC LIMIT ?",
        (like, like, limit)).fetchall()
    con.close()
    out, seen = [], set()
    for r in rows:
        if r["thread_id"] in seen:
            continue
        seen.add(r["thread_id"])
        text = r["content"] or ""
        i = text.lower().find(q.lower())
        snippet = text[max(0, i - 40): i + len(q) + 60].replace("\n", " ") if i >= 0 else text[:100]
        out.append({"thread_id": r["thread_id"], "snippet": snippet.strip(), "at": r["at"]})
    return out


def delete_messages(tid: str):
    con = _conn()
    con.execute("DELETE FROM messages WHERE thread_id=?", (tid,))
    con.commit()
    con.close()


def usage_rows(since_iso: str = "") -> list:
    """(thread_id, created_at, model, usage) for every answer with recorded usage."""
    con = _conn()
    rows = con.execute("SELECT thread_id, created_at, meta FROM messages WHERE role='assistant' "
                       "AND meta LIKE '%\"usage\"%' AND created_at >= ?", (since_iso,)).fetchall()
    con.close()
    out = []
    for r in rows:
        try:
            m = json.loads(r["meta"] or "{}")
        except ValueError:
            continue
        if m.get("usage"):
            out.append({"thread_id": r["thread_id"], "created_at": r["created_at"],
                        "model": m.get("model") or "?", "usage": m["usage"]})
    return out


def set_thread_parent(tid: str, parent_id: str, turn: int):
    con = _conn()
    con.execute("UPDATE threads SET parent_id=?, parent_turn=? WHERE id=?", (parent_id, turn, tid))
    con.commit()
    con.close()


def thread_parent(tid: str):
    """(parent chat id, user-message index it branched at), or (None, None)."""
    con = _conn()
    row = con.execute("SELECT parent_id, parent_turn FROM threads WHERE id=?", (tid,)).fetchone()
    con.close()
    return (row["parent_id"], row["parent_turn"]) if row and row["parent_id"] else (None, None)


def thread_children(tid: str) -> list:
    con = _conn()
    rows = con.execute("SELECT id, parent_turn, COALESCE(custom_title, title) AS title, updated_at FROM threads "
                       "WHERE parent_id=? AND COALESCE(archived, 0)=0 ORDER BY rowid", (tid,)).fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]
