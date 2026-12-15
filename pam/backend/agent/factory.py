"""TripPilot agent factory: primary trip_planner + 3 specialist sub-agents.

 interrupt_on pauses "ask" tools for human approval (resume via /api/chat/resume).
 Which tools ask, and which are withheld, comes from permissions.json (agent/permissions.py).
 Checkpointer (SQLite) gives per-thread memory; build once, cache by model key.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .permissions import RISK_TIERS, policy
from .prompts import PLANNER, RESEARCHER

# Tools that pause for approval under the current policy (kept for callers/tests).
RED_TOOLS = policy().interrupt_on(RISK_TIERS)

_checkpointer = None
_checkpointer_conn = None


async def get_checkpointer():
    """Shared AsyncSqliteSaver on pam/backend/checkpoints.db (created on demand)."""
    global _checkpointer, _checkpointer_conn
    if _checkpointer is not None:
        return _checkpointer
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from pathlib import Path
    db = Path(__file__).resolve().parent.parent / "checkpoints.db"
    _checkpointer_conn = await aiosqlite.connect(str(db))
    _checkpointer = AsyncSqliteSaver(_checkpointer_conn)
    await _checkpointer.setup()
    return _checkpointer


async def aclose_checkpointer():
    """Close the shared connection (tests/shutdown only; server keeps it open)."""
    global _checkpointer, _checkpointer_conn
    try:
        if _checkpointer_conn is not None:
            await _checkpointer_conn.close()
    except Exception:
        pass
    _checkpointer, _checkpointer_conn = None, None


def workspace_backend():
    """Virtual FS: per-thread scratch files in agent state, plus read-only routes
    /skills/ (Agent Skills) and /memory/ (AGENTS.md) backed by folders on disk."""
    from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
    from .skills import MEMORY_DIR, skills_dir
    return CompositeBackend(default=StateBackend(), routes={
        "/skills/": FilesystemBackend(root_dir=skills_dir(), virtual_mode=True),
        "/memory/": FilesystemBackend(root_dir=MEMORY_DIR, virtual_mode=True),
    })


def build_trip_agent(chat_model, tools: List[Any], checkpointer,
                     prompts: Dict[str, str], name: str = "trip_planner", mode: Optional[str] = None,
                     agent_models: Optional[Dict[str, Any]] = None,
                     md_agents: Optional[List[Dict[str, Any]]] = None):
    """Assemble the full TripPilot graph. tools = langchain tools (any superset).
    mode: which tools ask (agent/permissions.py). "plan": read tools only, no booking
    sub-agent, plus exit_plan_mode (agent/plan_mode.py)."""
    from deepagents import create_deep_agent
    try:
        from langchain.agents.middleware import TodoListMiddleware
        mw = [TodoListMiddleware()]
    except Exception:
        mw = []
    from .permissions import resolve_mode
    mode = resolve_mode(mode)  # None → the default mode from settings.json
    pol = policy()
    tools = [t for t in tools if pol.decide(t.name) != "deny"]
    if mode == "plan":
        from .plan_mode import is_read_only
        tools = [t for t in tools if is_read_only(t.name, RISK_TIERS)]
    by_name = {t.name: t for t in tools}

    def pick(names: List[str]) -> List[Any]:
        got = [by_name[n] for n in names if n in by_name]
        return got or list(tools)

    subs = [
        {"name": "destination_researcher",
         "description": "Research a destination: guide sections, top places per theme, best areas to stay (with URLs)",
         "system_prompt": prompts["researcher"],
         "tools": pick(["destination_guide", "nearby_places", "web_lookup"])},
        {"name": "logistics_planner",
         "description": "Per-day weather, ordered routes with km/minutes, currency + budget tables",
         "system_prompt": prompts["logistics"],
         "tools": pick(["weather_forecast", "climate_typical", "travel_distance",
                        "currency", "budget_calc", "web_lookup"])},
        {"name": "researcher",
         "description": "Read-only research on any travel question (destination, route, event, rules); returns findings with URLs",
         "system_prompt": prompts.get("researcher_builtin", RESEARCHER),
         "tools": [t for t in tools if RISK_TIERS.get(t.name, "read") == "read"]},
        {"name": "planner",
         "description": "Turn research findings into a day-by-day plan and budget split (no lookups)",
         "system_prompt": prompts.get("planner", PLANNER),
         "tools": [by_name[n] for n in ("budget_calc",) if n in by_name]},
        {"name": "booking_agent",
         "description": "Sandbox hotel/cab bookings only (no payment, simulated confirmations)",
         "system_prompt": prompts["booking"],
         "tools": pick(["book_hotel", "book_cab"]),
         "interrupt_on": pol.interrupt_on(["book_hotel", "book_cab"], mode)},
    ]
    # Sub-agents from agents/*.md (agent/md_ext.py): their listed tools, or every read tool.
    from .guardrails import UNTRUSTED_RULE
    read_tools = [t for t in tools if RISK_TIERS.get(t.name, "read") == "read"]
    for a in md_agents or []:
        chosen = [by_name[n] for n in a["tools"] if n in by_name] if a["tools"] else read_tools
        if not chosen:  # e.g. plan mode took away every tool it listed
            continue
        spec = {"name": a["name"], "description": a["description"],
                "system_prompt": f"{a['prompt']}\n\n{UNTRUSTED_RULE}", "tools": chosen}
        asks = pol.interrupt_on([t.name for t in chosen], mode)
        if asks:
            spec["interrupt_on"] = asks
        subs.append(spec)
    from .middleware import main_middleware, subagent_middleware
    for s in subs:  # model per sub-agent (agent/models.py roles); absent = inherit
        if (agent_models or {}).get(s["name"]) is not None:
            s["model"] = agent_models[s["name"]]
        s["middleware"] = subagent_middleware(s["name"])  # tool-call cap + time budget
    mw += main_middleware(mode)
    from .ask import make_ask_user_tool
    from .memory import make_remember_tool
    extra = [make_ask_user_tool(), make_remember_tool()]  # main agent only
    if mode == "plan":
        from .plan_mode import PLAN_RULE, make_exit_plan_mode_tool
        subs = [s for s in subs if s["name"] != "booking_agent"]
        extra.append(make_exit_plan_mode_tool())
        prompts = {**prompts, "main": f"{prompts['main']}\n\n{PLAN_RULE}"}
    from .skills import skills_dir
    from deepagents.middleware.filesystem import FilesystemPermission
    return create_deep_agent(
        model=chat_model,
        tools=[*tools, *extra],
        system_prompt=prompts["main"],
        middleware=mw,
        subagents=subs,
        interrupt_on=pol.interrupt_on(by_name, mode),
        checkpointer=checkpointer,
        backend=workspace_backend(),
        skills=["/skills/"] if skills_dir().exists() else None,
        # AGENTS.md is added to the system prompt by main._trip_prompts (fresh on every
        # rebuild); Deep Agents' memory middleware would cache it per chat.
        # Skills and instructions are read-only for the agent.
        permissions=[FilesystemPermission(operations=["write"], paths=["/skills/**", "/memory/**"],
                                          mode="deny")],
        name=name,
    )
