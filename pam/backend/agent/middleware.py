"""Agent middleware (harness catalog: Nesting limits, Tool-result hygiene, Task list,
System reminders, Interrupt & steer).

  subagent_middleware()  per sub-agent: tool-call cap and wall-clock budget
  main_middleware()      main agent: clear old tool results, reminders, steering

Limits come from settings.json (`budgets.subagentMaxTools`, `budgets.subagentMaxSeconds`,
`context.clearToolResultsAt`, `context.keepToolResults`); 0 turns one off.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from langchain.agents.middleware import (AgentMiddleware, ClearToolUsesEdit, ContextEditingMiddleware,
                                         ToolCallLimitMiddleware, hook_config)
from langchain.agents.middleware.types import AgentState
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from typing_extensions import NotRequired

from .settings import num


# ------------------------------------------------------------------ sub-agent budget
class _BudgetState(AgentState):
    budget_started: NotRequired[float]


class SubagentTimeBudget(AgentMiddleware):
    """Ends a sub-agent that runs past its time budget, handing back what its tools found."""
    state_schema = _BudgetState

    def __init__(self, name: str, seconds: float):
        super().__init__()
        self.agent_name, self.seconds = name, seconds

    @property
    def name(self) -> str:  # one instance per sub-agent
        return f"SubagentTimeBudget[{self.agent_name}]"

    def before_agent(self, state, runtime) -> Optional[Dict[str, Any]]:
        return {"budget_started": time.time()}

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime) -> Optional[Dict[str, Any]]:
        started = state.get("budget_started") or time.time()
        if not self.seconds or time.time() - started < self.seconds:
            return None
        found = [str(m.content)[:600] for m in state.get("messages", []) if isinstance(m, ToolMessage)]
        text = (f"Stopped after {int(self.seconds)}s (this sub-agent's time budget). Findings so far:\n"
                + ("\n".join(f"- {f}" for f in found[-6:]) or "- nothing yet"))
        return {"messages": [AIMessage(content=text)], "jump_to": "end"}


def subagent_middleware(name: str) -> List[AgentMiddleware]:
    out: List[AgentMiddleware] = []
    tools = int(num("budgets.subagentMaxTools"))
    secs = num("budgets.subagentMaxSeconds")
    if tools:
        # "continue": calls past the cap get an error result, so the sub-agent wraps up.
        mw = ToolCallLimitMiddleware(run_limit=tools, exit_behavior="continue")
        out.append(mw)
    if secs:
        out.append(SubagentTimeBudget(name, secs))
    return out


# ------------------------------------------------------------------ steering
class _Steer:
    """Messages the user sent while a run was going: the run picks them up before its
    next model call (instead of waiting for the run to end)."""

    def __init__(self):
        self._pending: Dict[str, List[str]] = {}
        self._delivered: Dict[str, List[str]] = {}
        self._lock = threading.Lock()

    def add(self, thread_id: str, text: str) -> None:
        with self._lock:
            self._pending.setdefault(thread_id, []).append(text)

    def take(self, thread_id: str) -> List[str]:
        with self._lock:
            got = self._pending.pop(thread_id, [])
            if got:
                self._delivered.setdefault(thread_id, []).extend(got)
            return got

    def delivered(self, thread_id: str) -> List[str]:
        with self._lock:
            return self._delivered.pop(thread_id, [])

    def pending(self, thread_id: str) -> List[str]:
        with self._lock:
            return list(self._pending.get(thread_id, []))

    def drop(self, thread_id: str) -> List[str]:
        with self._lock:
            return self._pending.pop(thread_id, [])


STEER = _Steer()


class SteerMiddleware(AgentMiddleware):
    """Adds messages typed during the run to the conversation before the next model call."""

    def before_model(self, state, runtime) -> Optional[Dict[str, Any]]:
        from .reliability import current_thread
        tid = current_thread.get()
        texts = STEER.take(tid) if tid else []
        if not texts:
            return None
        return {"messages": [HumanMessage(content=f"(Sent while you were working) {t}") for t in texts]}


# ------------------------------------------------------------------ reminders
MODE_REMINDERS = {
    "default": "Saving, exporting, emails, reminders and bookings each pause for the user's approval.",
    "accept-writes": "Saving and exporting run directly; emails, reminders and bookings pause for approval.",
    "autonomous": ("Every action runs without approval except locked tools. Only do what the user asked; "
                   "confirm anything costly in your answer."),
}
STALE_AFTER = 3  # model replies without a write_todos call while the list has open items


def stale_todos(messages: List[Any], todos: List[Dict[str, Any]]) -> bool:
    if not todos or all(t.get("status") == "completed" for t in todos):
        return False
    since = 0
    for m in reversed(messages):
        if isinstance(m, AIMessage):
            if any(c.get("name") == "write_todos" for c in (m.tool_calls or [])):
                break
            since += 1
    return since >= STALE_AFTER


class ReminderMiddleware(AgentMiddleware):
    """Short reminders added to the system prompt for one model call only: the chat's mode
    at the start of a turn, and a nudge when the task list has gone stale."""

    def __init__(self, mode: str):
        super().__init__()
        self.mode = mode

    def _reminders(self, state) -> List[str]:
        msgs = state.get("messages", []) or []
        out = []
        if msgs and isinstance(msgs[-1], HumanMessage) and self.mode in MODE_REMINDERS:
            out.append(f"Mode for this chat: {self.mode}. {MODE_REMINDERS[self.mode]}")
        if stale_todos(msgs, state.get("todos") or []):
            out.append("Your task list hasn't been updated for a while. Call write_todos to mark "
                       "finished items completed (or drop ones you no longer need).")
        return out

    def _apply(self, request):
        notes = self._reminders(request.state)
        if not notes:
            return request
        block = "\n\n<system-reminder>\n" + "\n".join(notes) + "\n</system-reminder>"
        sm = request.system_message
        content = sm.content if sm is not None else ""
        if isinstance(content, list):
            content = [*content, {"type": "text", "text": block}]
        else:
            content = f"{content}{block}"
        return request.override(system_message=SystemMessage(content=content))

    def wrap_model_call(self, request, handler):
        return handler(self._apply(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._apply(request))


# ------------------------------------------------------------------ main agent stack
KEEP_TOOLS = ("write_todos", "ask_user", "remember", "exit_plan_mode")


def main_middleware(mode: str) -> List[AgentMiddleware]:
    out: List[AgentMiddleware] = [SteerMiddleware(), ReminderMiddleware(mode)]
    trigger = int(num("context.clearToolResultsAt"))
    if trigger:
        out.append(ContextEditingMiddleware(edits=[ClearToolUsesEdit(
            trigger=trigger, keep=int(num("context.keepToolResults")), exclude_tools=KEEP_TOOLS,
            placeholder="[older tool result cleared to save context; call the tool again if needed]")]))
    return out
