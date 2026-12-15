"""Plan mode (harness catalog: Plan mode, Plan approval).

A chat in plan mode runs on a second graph that only has read tools (no save,
export, email, reminder or booking) plus exit_plan_mode. The agent researches,
then submits its plan through exit_plan_mode, which pauses the run on an
interrupt. The user approves, edits or rejects it:
  approve / edit  → the chat leaves plan mode and the normal agent carries out
                    the (edited) plan in the same turn;
  reject          → the plan agent gets the reason and revises the plan.
Pure helpers here; wiring lives in agent/factory.py and main.py.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

PLAN_TOOL = "exit_plan_mode"
MODES = ("default", "plan")

PLAN_RULE = """PLAN MODE (active for this chat):
You can only research (weather, guides, places, routes, budgets, web). Saving, exporting,
emailing, reminders and bookings are not available. Research what you need, then call
exit_plan_mode ONCE with the complete plan as markdown: the day-by-day outline, the budget
split, and every action you will take after approval (e.g. "save the trip", "book a cab
airport → Calangute, Sat 10:00"). Don't write the plan in your answer text as well."""


def is_read_only(tool: str, risk_tiers: Dict[str, str]) -> bool:
    """Tools allowed in plan mode: everything without a write / send / booking tier."""
    return risk_tiers.get(tool, "read") == "read"


def make_exit_plan_mode_tool():
    from langchain_core.tools import tool
    from langgraph.types import interrupt

    @tool(PLAN_TOOL)
    def exit_plan_mode(plan: str) -> str:
        """Submit your complete plan (markdown) for the user's approval. Call this once when
        your research is done. Nothing is saved, sent or booked until the user approves."""
        reply = interrupt({"type": PLAN_TOOL, "plan": plan.strip()[:8000]})
        d = reply if isinstance(reply, dict) else {"type": str(reply)}
        kind = str(d.get("type", "approve"))
        if kind == "reject":
            reason = str(d.get("message") or "").strip() or "no reason given"
            return (f"The user rejected the plan ({reason}). Revise it and call exit_plan_mode "
                    "again with the new plan.")
        return ("The user approved the plan. Reply with one short line saying you'll carry it "
                "out now. Don't repeat the plan.")

    return exit_plan_mode


def parse_interrupt_value(val: Any) -> Optional[Dict[str, str]]:
    if isinstance(val, dict) and val.get("type") == PLAN_TOOL:
        return {"plan": str(val.get("plan", ""))}
    return None


def execute_prompt(plan: str) -> str:
    """The message that starts the normal agent after approval."""
    return ("Carry out this approved plan now. Do every action it lists (actions that need "
            f"approval will still ask me). Then give a short summary.\n\n{plan}")
