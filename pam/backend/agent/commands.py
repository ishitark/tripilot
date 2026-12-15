"""Built-in slash commands (harness catalog: Built-in commands, Same on both surfaces).

Handled by the backend, so the web UI and the CLI get the same set:
  /help              commands and skills
  /cost              tokens and estimated cost for this chat
  /compact [focus]   summarize the chat so far and continue from the summary
  /clear             forget earlier messages in this chat (the transcript is kept)
  /skills            the skills TripPilot can use
  /permissions [reset]  what needs approval; reset forgets "always allow" choices
  /mode [default|accept-writes|plan|autonomous]  how much asks for approval in this chat
  /refresh           move this chat to the latest settings, prompts and extensions
  /model [p/m]       the model in use, backups and roles; switch this chat's model
  /doctor            check settings, extensions and MCP servers
  /export [json]     download this chat
  /style [name]      answer style for new chats
  /hooks             policy hooks that run on events
  /memory, /remember <fact>, /forget <id|words|everything>  long-term memory
Anything else starting with "/" is either a skill (`/family-trip …`) or ordinary text.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

BUILTINS: Dict[str, str] = {
    "help": "Show commands and skills",
    "cost": "Tokens and estimated cost for this chat",
    "compact": "Summarize this chat and continue from the summary (optional focus)",
    "clear": "Forget earlier messages in this chat",
    "skills": "List the skills TripPilot can use",
    "permissions": "What needs your approval (`/permissions reset` forgets always-allow)",
    "mode": "How much asks for approval: `/mode default`, `accept-writes`, `plan`, `autonomous`",
    "refresh": "Move this chat to the latest settings, prompts and extensions",
    "model": "Show the model, backups and roles; `/model provider/model` switches this chat",
    "doctor": "Check settings, extensions and MCP servers",
    "export": "Download this chat as Markdown (`/export json` for the full transcript)",
    "style": "Answer style: `/style concise`, `detailed`, `default` or a custom one",
    "hooks": "Policy hooks that run on events (tool calls, prompts, stops)",
    "memory": "What I remember about you across chats",
    "remember": "Remember a lasting fact (`/remember I'm vegetarian`)",
    "forget": "Forget a fact by id or words (`/forget everything` clears all)",
    "mcp": "MCP: TripPilot's own server and connected servers (`/mcp reload`)",
    "background": "Run a request in the background and get notified (`/background <request>`)",
    "runs": "Recent background and scheduled runs",
    "schedule": "Repeat a request on a schedule (`/schedule 0 9 * * 1 | <request>`)",
    "schedules": "List schedules",
    "unschedule": "Stop a schedule (`/unschedule <id>`)",
}


def parse(message: str) -> Optional[Tuple[str, str]]:
    """(command, args) for a built-in command, else None."""
    m = re.match(r"^\s*/([a-z]+)\b\s*(.*)$", message or "", re.S)
    if not m or m.group(1) not in BUILTINS:
        return None
    return m.group(1), m.group(2).strip()


MODE_HELP = {
    "default": "Saving, exporting, emails, reminders and bookings each ask for your approval.",
    "accept-writes": "Saving and exporting run directly; emails, reminders and bookings still ask.",
    "plan": ("I research with read-only tools, then show you a plan to approve before anything "
             "is saved, sent or booked."),
    "autonomous": ("Everything runs without asking, except tools your admin locked or set to ask. "
                   "Use with care: bookings and emails go through."),
}


def mode_text(mode: str, autonomous_allowed: bool = True) -> str:
    lines = [f"**Mode: {mode}.** {MODE_HELP.get(mode, '')}", "", "Modes:"]
    for m, desc in MODE_HELP.items():
        off = " *(turned off by your admin)*" if m == "autonomous" and not autonomous_allowed else ""
        lines.append(f"- `/mode {m}`: {desc}{off}")
    lines.append("- `/mode reset`: follow the default mode from settings.json")
    return "\n".join(lines)


def refresh_text(old_id: str, new_id: str, changes: List[str]) -> str:
    if old_id == new_id:
        return f"This chat already uses the latest config (`{new_id}`)."
    what = "\n".join(f"- {c}" for c in changes) or "- (no visible differences)"
    return (f"This chat now uses the latest config (`{old_id or 'none'}` → `{new_id}`). Changes:\n{what}")


def help_text(skills: List[dict]) -> str:
    lines = ["**Commands**", *[f"- `/{k}`: {v}" for k, v in BUILTINS.items()]]
    if skills:
        lines += ["", "**Skills** (type `/name` and your request, or just ask; I pick them myself too)",
                  *[f"- `/{s['name']}`: {s['description']}" for s in skills]]
    lines += ["", "Anything else: just describe your trip, e.g. “Plan 3 days in Goa, budget ₹20k”."]
    return "\n".join(lines)


def skills_text(skills: List[dict], problems: List[str]) -> str:
    if not skills:
        out = "No skills are installed."
    else:
        out = "\n".join(["**Skills**", *[f"- `/{s['name']}`: {s['description']}" for s in skills]])
    if problems:
        out += "\n\n**Skipped files**\n" + "\n".join(f"- {p}" for p in problems)
    return out


def permissions_text(p: Dict[str, object], cleared: Optional[List[str]] = None) -> str:
    tiers = p.get("risk_tiers", {}) or {}
    ask = sorted(t for t, tier in tiers.items() if tier in ("external_send", "booking")
                 and t not in (p.get("always_allowed") or []) and t not in (p.get("deny") or []))
    lines = []
    if cleared is not None:
        lines.append(f"Reset. I'll ask again before: {', '.join(f'`{c}`' for c in cleared)}."
                     if cleared else "Nothing to reset: no always-allow choices were saved.")
        lines.append("")
    lines += ["**Asks before running**", *[f"- `{t}`" for t in ask or ["(nothing)"]]]
    if p.get("ask"):
        lines += [f"- `{r}` (team rule)" for r in p["ask"]]  # type: ignore[union-attr]
    if p.get("always_allowed"):
        lines += ["", "**Always allowed (your choice)**", *[f"- `{t}`" for t in p["always_allowed"]]]  # type: ignore[union-attr]
    lines += ["", "**Never available**", *[f"- `{r}`" for r in p.get("deny") or []]]  # type: ignore[union-attr]
    if p.get("locked"):
        lines += ["", "Locked by the team (always ask): " + ", ".join(f"`{g}`" for g in p["locked"])]  # type: ignore[union-attr]
    return "\n".join(lines)


def hooks_text(d: Dict[str, object]) -> str:
    hooks = d.get("hooks") or []
    lines = ["**Hooks**" + (f" ({d.get('source')})" if hooks else "")]
    lines += [f"- {h['event']} `{h['matcher']}` → {h['type']} `{h['target']}` "
              f"(timeout {h['timeout']:g}s, fail {h['failMode']})" for h in hooks] or ["- none configured"]  # type: ignore[index,union-attr]
    if d.get("problems"):
        lines += ["", "**Skipped**", *[f"- {p}" for p in d["problems"]]]  # type: ignore[union-attr]
    return "\n".join(lines)


def memory_text(facts: List[dict]) -> str:
    if not facts:
        return ("I don't remember anything about you yet. Tell me a lasting preference, or use "
                "`/remember I'm vegetarian`.")
    lines = ["**What I remember about you**",
             *[f"- {f['text']}  `{f['id']}` · saved {str(f.get('saved', ''))[:10]}" for f in facts],
             "", "`/forget <id or words>` removes one, `/forget everything` clears all."]
    return "\n".join(lines)


def mcp_text(d: Dict[str, object]) -> str:
    srv = d.get("server") or {}
    cli = d.get("client") or {}
    lines = ["**TripPilot as an MCP server**", f"- URL: `http://127.0.0.1:8101{srv.get('url', '/mcp/')}` "  # type: ignore[union-attr]
             "(header `Authorization: Bearer <PAM_TOKEN>`)",
             f"- Tools: {', '.join(f'`{x}`' for x in srv.get('tools', [])) or 'none'}", "",  # type: ignore[union-attr]
             "**Connected MCP servers** (mcp.json)"]
    servers = cli.get("servers") or {}  # type: ignore[union-attr]
    lines += [f"- {k}: {v}" for k, v in servers.items()] or ["- none configured"]
    if cli.get("problems"):  # type: ignore[union-attr]
        lines += ["", "**Skipped**", *[f"- {p}" for p in cli["problems"]]]  # type: ignore[index]
    return "\n".join(lines)


def runs_text(runs: List[dict]) -> str:
    if not runs:
        return "No background runs yet. Try `/background <request>`."
    icon = {"complete": "✓", "running": "…", "queued": "…", "error": "✕", "cancelled": "✕",
            "awaiting_approval": "!", "awaiting_input": "?", "awaiting_plan": "!"}
    lines = ["**Recent runs**"]
    for r in runs:
        lines.append(f"- {icon.get(r['status'], '·')} `{r['id']}` {r['kind']} · {r['status']} · "
                     f"“{(r.get('prompt') or '')[:50]}” · chat `{r['thread_id']}`")
    return "\n".join(lines)


def schedules_text(items: List[dict]) -> str:
    if not items:
        return "No schedules. Example: `/schedule 0 9 * * 1 | Check the weather for my saved trips`."
    return "\n".join(["**Schedules**", *[
        f"- `{s['id']}` {s['when']}: “{s['prompt'][:60]}” · next {str(s.get('next_run') or '')[:16].replace('T', ' ')}"
        + ("" if s.get("enabled") else " (paused)") for s in items]])


def rollup(rows: List[Dict[str, Any]], now_iso: str) -> Dict[str, Any]:
    """Usage totals across chats: today, last 7 days, all time, and by model."""
    from datetime import datetime, timedelta
    now = datetime.fromisoformat(now_iso)
    cut = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
           "7 days": (now - timedelta(days=7)).isoformat(), "all time": ""}
    out: Dict[str, Any] = {k: {"tokens": 0, "cost_usd": 0.0, "answers": 0, "chats": set()} for k in cut}
    models: Dict[str, Dict[str, float]] = {}
    for r in rows:
        u = r["usage"]
        tok = int(u.get("input_tokens", 0) or 0) + int(u.get("output_tokens", 0) or 0)
        for k, since in cut.items():
            if r["created_at"] >= since:
                b = out[k]
                b["tokens"] += tok
                b["cost_usd"] += float(u.get("cost_usd", 0) or 0)
                b["answers"] += 1
                b["chats"].add(r["thread_id"])
        m = models.setdefault(r["model"], {"tokens": 0, "cost_usd": 0.0, "answers": 0})
        m["tokens"] += tok
        m["cost_usd"] += float(u.get("cost_usd", 0) or 0)
        m["answers"] += 1
    for b in out.values():
        b["chats"] = len(b["chats"])
    return {"periods": out, "models": models}


def cost_text(usage: Dict[str, float], turns: int, limit: int,
              totals: Optional[Dict[str, Any]] = None) -> str:
    tokens = int(usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
    lines = [f"**This chat** ({turns} answer{'s' if turns != 1 else ''})",
             f"- Tokens: {tokens:,} ({int(usage.get('input_tokens', 0)):,} in, "
             f"{int(usage.get('output_tokens', 0)):,} out)",
             f"- Estimated model cost: ${usage.get('cost_usd', 0):.4f}",
             f"- Tool calls: {int(usage.get('tool_calls', 0))}"]
    if limit:
        lines.append(f"- Chat budget used: {min(100, tokens * 100 // max(limit, 1))}% of {limit:,} tokens")
    if totals:
        lines += ["", "**All chats**", "", "| Period | Chats | Answers | Tokens | Est. cost |", "|---|---|---|---|---|"]
        for k, b in totals["periods"].items():
            lines.append(f"| {k} | {b['chats']} | {b['answers']} | {b['tokens']:,} | ${b['cost_usd']:.4f} |")
        top = sorted(totals["models"].items(), key=lambda kv: -kv[1]["tokens"])[:5]
        if top:
            lines += ["", "**By model**"] + [f"- {m}: {v['tokens']:,} tokens, {v['answers']} answers, "
                                             f"${v['cost_usd']:.4f}" for m, v in top]
    return "\n".join(lines)


def model_text(current: str, default: str, chain: List[str], roles: Dict[str, str],
               available: List[str]) -> str:
    lines = [f"**Model for this chat:** {current}", f"- Default: {default}",
             f"- Backups, in order: {', '.join(chain) or 'none with a key'}"]
    if roles:
        lines.append("- Roles: " + ", ".join(f"{k} → {v}" for k, v in roles.items()))
    lines += ["", "Switch with `/model provider/model`, e.g. " + ", ".join(f"`{a}`" for a in available[:4])]
    return "\n".join(lines)


def doctor_text(d: Dict[str, Any]) -> str:
    lines = ["**Doctor**", ""]
    for k, probs in d["problems"].items():
        lines.append(f"- {'✓' if not probs else '✗'} {k}" + ("" if not probs else ": " + "; ".join(probs)))
    for k, v in (d.get("mcp_servers") or {}).items():
        lines.append(f"- {'✓' if str(v).startswith('ok') else '✗'} MCP server {k}: {v}")
    lines.append(f"- Skills: {', '.join(d.get('skills') or []) or 'none'} · hooks: {d.get('hooks', 0)}")
    return "\n".join(lines)


def style_text(current: str, styles: Dict[str, str]) -> str:
    lines = [f"**Answer style:** {current}", ""]
    lines += [f"- `/style {k}`: {v}" + (" ✓" if k == current else "") for k, v in styles.items()]
    lines += ["", "A new style applies to new chats; `/refresh` moves this chat to it. "
                  "Custom styles: output-styles/<name>.md"]
    return "\n".join(lines)
