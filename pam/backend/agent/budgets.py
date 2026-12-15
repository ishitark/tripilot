"""Run budgets (harness catalog: Budgets, Runaway).

Each agent run gets caps on model tokens, estimated cost, wall-clock time and
tool calls. Each thread gets a lifetime token cap. When a cap is hit the run
stops feeding the agent and the caller composes an answer from what was found
so far, plus a notice saying which limit was reached.

Limits come from settings.json `budgets` (PAM_RUN_* env vars override); 0 disables a limit.
Pure module: no FastAPI / LangChain imports.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


def _setting(key: str) -> float:
    from .settings import num
    return num(f"budgets.{key}")


# USD per 1M tokens (input, output). Free-tier models cost 0; extend via
# PAM_PRICE_<PROVIDER> = "in,out" (e.g. PAM_PRICE_ANTHROPIC="3,15").
_PRICES: Dict[str, tuple] = {"anthropic": (3.0, 15.0), "openai": (2.5, 10.0)}


def price_for(provider: str, model: str = "") -> tuple:
    if model:  # capability registry / models.json first
        from .models import price
        p = price(provider, model)
        if p is not None:
            return p
    raw = os.getenv(f"PAM_PRICE_{provider.upper()}", "")
    if raw:
        try:
            a, b = (float(x) for x in raw.split(",", 1))
            return a, b
        except ValueError:
            pass
    return _PRICES.get(provider, (0.0, 0.0))


@dataclass
class RunBudget:
    provider: str = ""
    model: str = ""
    max_tokens: int = field(default_factory=lambda: int(_setting("runMaxTokens")))
    max_cost_usd: float = field(default_factory=lambda: _setting("runMaxCostUsd"))
    max_seconds: float = field(default_factory=lambda: _setting("runMaxSeconds"))
    max_tool_calls: int = field(default_factory=lambda: int(_setting("runMaxTools")))
    started: float = field(default_factory=time.time)
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    peak_input: int = 0   # largest single prompt: how full the context window got
    stopped: Optional[str] = None  # which limit ended the run

    def add_usage(self, usage: Any) -> None:
        """LangChain usage_metadata dict (input_tokens/output_tokens) or {input, output}."""
        if not isinstance(usage, dict):
            return
        n = int(usage.get("input_tokens", usage.get("input", 0)) or 0)
        self.input_tokens += n
        self.peak_input = max(self.peak_input, n)
        self.output_tokens += int(usage.get("output_tokens", usage.get("output", 0)) or 0)

    def add_tool_call(self) -> None:
        self.tool_calls += 1

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cost_usd(self) -> float:
        pin, pout = price_for(self.provider, self.model)
        return (self.input_tokens * pin + self.output_tokens * pout) / 1_000_000

    def elapsed(self) -> float:
        return time.time() - self.started

    def remaining_seconds(self) -> Optional[float]:
        return max(0.1, self.max_seconds - self.elapsed()) if self.max_seconds else None

    def check(self) -> Optional[str]:
        """Name of the first limit hit, else None. Sticky once set."""
        if self.stopped:
            return self.stopped
        if self.max_tool_calls and self.tool_calls >= self.max_tool_calls:
            self.stopped = "tool_calls"
        elif self.max_tokens and self.tokens >= self.max_tokens:
            self.stopped = "tokens"
        elif self.max_cost_usd and self.cost_usd >= self.max_cost_usd:
            self.stopped = "cost"
        elif self.max_seconds and self.elapsed() >= self.max_seconds:
            self.stopped = "time"
        return self.stopped

    def stop(self, reason: str) -> None:
        self.stopped = self.stopped or reason

    def usage(self) -> Dict[str, Any]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cost_usd": round(self.cost_usd, 5), "tool_calls": self.tool_calls,
                "seconds": round(self.elapsed(), 1)}

    def notice(self) -> str:
        if not self.stopped:
            return ""
        what ={"tool_calls": f"{self.max_tool_calls} tool calls",
                "tokens": f"{self.max_tokens:,} tokens",
                "cost": f"${self.max_cost_usd:.2f} of model cost",
                "time": f"{int(self.max_seconds)} seconds",
                "thread_tokens": f"{thread_limit():,} tokens for this chat"}.get(self.stopped or "", "its limit")
        if self.stopped == "loop":
            return ("I stopped because I kept repeating the same lookup without getting anywhere. "
                    "Here's what I found so far.")
        if self.stopped == "malformed":
            return ("I stopped because my tool calls kept coming out malformed. "
                    "Here's what I found so far.")
        if self.stopped == "tool_calls":
            return ""  # normal for TripPilot: the 4-call cap is part of the design, not an error
        if self.stopped == "thread_tokens":
            return f"This chat has used its budget of {what}. Start a new chat to keep planning."
        return f"I stopped early because this run reached its limit of {what}. Here's what I found so far."


# ------------------------------------------------------------ per-thread totals
_THREAD_TOKENS: Dict[str, int] = {}
_LOCK = threading.Lock()


def thread_limit() -> int:
    return int(_setting("threadMaxTokens"))


def thread_tokens(thread_id: str) -> int:
    return _THREAD_TOKENS.get(thread_id, 0)


def seed_thread(thread_id: str, tokens: int) -> None:
    """Load a stored total once (e.g. from the transcript) after a restart."""
    with _LOCK:
        _THREAD_TOKENS.setdefault(thread_id, int(tokens or 0))


def record_thread(thread_id: str, tokens: int, cost: float = 0.0) -> int:
    try:  # hosted demo: feeds the global daily token/cost cap (no-op otherwise)
        import demo
        demo.record_usage(tokens, cost)
    except ImportError:
        pass
    with _LOCK:
        _THREAD_TOKENS[thread_id] = _THREAD_TOKENS.get(thread_id, 0) + int(tokens or 0)
        return _THREAD_TOKENS[thread_id]


def thread_over_limit(thread_id: str) -> bool:
    lim = thread_limit()
    return bool(lim) and thread_tokens(thread_id) >= lim
