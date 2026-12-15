"""ask_user tool (harness catalog: Ask the user).

The agent asks ONE structured question and the run pauses on a LangGraph
interrupt. The UI shows the options as buttons; the user's next message (a
button or typed text) resumes the run with {"answer": ...}.
"""
from __future__ import annotations

from typing import List, Optional

ASK_TOOL = "ask_user"

ASK_RULE = """ASKING THE USER:
When a detail you truly need is missing (dates, budget, number of people) or a choice is
really the user's (e.g. which of 2-4 areas or hotels), call ask_user with ONE short question
and 2-4 short options. Don't ask about things you can assume sensibly (state the assumption
instead), and never ask more than one question per turn. Never write the question in your
answer text as well; ask_user shows it to the user."""


def _short(option, limit: int = 70) -> str:
    """Trim an option to a button-sized label at a word boundary."""
    s = " ".join(str(option).split())
    if len(s) <= limit:
        return s
    return s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-(/") + "…"


def make_ask_user_tool():
    from langchain_core.tools import tool
    from langgraph.types import interrupt

    @tool(ASK_TOOL)
    def ask_user(question: str, options: Optional[List[str]] = None) -> str:
        """Ask the user ONE short question and wait for the answer. Use only when a detail you
        need is missing or a real choice is theirs. Give 2-4 short options (a few words each)
        when you can; the user may also type their own answer."""
        opts = [_short(o) for o in (options or []) if str(o).strip()][:4]
        reply = interrupt({"type": ASK_TOOL, "question": question.strip()[:300], "options": opts})
        answer = reply.get("answer") if isinstance(reply, dict) else reply
        return f"The user answered: {str(answer or '').strip()[:500] or '(no answer)'}"

    return ask_user


def parse_interrupt_value(val) -> Optional[dict]:
    """{question, options} when an interrupt value came from ask_user, else None."""
    if isinstance(val, dict) and val.get("type") == ASK_TOOL:
        return {"question": str(val.get("question", "")), "options": list(val.get("options") or [])}
    return None
