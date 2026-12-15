"""Model layer (harness catalog: Model roles, Capability registry, Model per agent,
Model certification).

Roles
  strong            the main loop: the model picked in the UI / CLI / API
  fast              titles, follow-up chips, the scope classifier, compaction, prompt hooks
  subagent-default  sub-agents that don't name their own model ("inherit" = strong)
Per agent: models.json "agents" maps a sub-agent name to a role or "provider/model".

Capability registry: per model, the context window, tool calling, parallel tools,
vision, reasoning, structured output and price (USD per 1M tokens in/out). The
harness adapts: no tool calling → the model can't run the agent; no vision →
images are dropped with a notice; price feeds the cost budget; ~80% of the window
→ the chat is compacted before the next turn.

Certification: scripts/eval_gate.py --live --certify records a model's eval result
in evals/certified.json; GET /api/models shows it. PAM_REQUIRE_CERTIFIED=1 lets
only certified models run the agent.

models.json (optional, PAM_MODELS_FILE) overrides any of this:
  {"roles": {"fast": "gemini/gemini-3.5-flash-lite", "subagent-default": "inherit"},
   "agents": {"destination_researcher": "fast"},
   "models": {"openrouter/some-model": {"context_window": 131072, "vision": false}}}
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent

# Known models. Free-tier models cost 0. Values are conservative where unsure.
REGISTRY: Dict[str, Dict[str, Any]] = {
    "gemini/gemini-3.5-flash-lite": {"context_window": 1_048_576, "tool_calling": True, "parallel_tools": True,
                                     "vision": True, "reasoning": True, "structured_output": True,
                                     "price_in": 0.0, "price_out": 0.0},
    "gemini/gemini-3.5-flash": {"context_window": 1_048_576, "tool_calling": True, "parallel_tools": True,
                                "vision": True, "reasoning": True, "structured_output": True,
                                "price_in": 0.0, "price_out": 0.0},
    "groq/openai/gpt-oss-20b": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                "vision": False, "reasoning": True, "structured_output": True},
    "mistral/ministral-8b-latest": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                    "vision": False, "reasoning": False, "structured_output": True,
                                    "price_in": 0.0, "price_out": 0.0},
    "mistral/ministral-14b-latest": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                     "vision": True, "reasoning": False, "structured_output": True,
                                     "price_in": 0.0, "price_out": 0.0},
    "mistral/mistral-small-latest": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                     "vision": True, "reasoning": False, "structured_output": True,
                                     "price_in": 0.0, "price_out": 0.0},
    "mistral/mistral-medium-latest": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                      "vision": True, "reasoning": False, "structured_output": True,
                                      "price_in": 0.0, "price_out": 0.0},
    "groq/openai/gpt-oss-120b": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                                 "vision": False, "reasoning": True, "structured_output": True},
    "cerebras/gpt-oss-120b": {"context_window": 131_072, "tool_calling": True, "parallel_tools": True,
                              "vision": False, "reasoning": True, "structured_output": True},
    "cerebras/qwen-3-32b": {"context_window": 32_768, "tool_calling": True, "parallel_tools": False,
                            "vision": False, "reasoning": True, "structured_output": True},
    "openai/gpt-4o-mini": {"context_window": 128_000, "tool_calling": True, "parallel_tools": True,
                           "vision": True, "reasoning": False, "structured_output": True,
                           "price_in": 0.15, "price_out": 0.6},
    "openai/gpt-4o": {"context_window": 128_000, "tool_calling": True, "parallel_tools": True,
                      "vision": True, "reasoning": False, "structured_output": True,
                      "price_in": 2.5, "price_out": 10.0},
    "anthropic/claude-sonnet-4-20250514": {"context_window": 200_000, "tool_calling": True,
                                           "parallel_tools": True, "vision": True, "reasoning": True,
                                           "structured_output": True, "price_in": 3.0, "price_out": 15.0},
    "anthropic/claude-3-5-haiku-20241022": {"context_window": 200_000, "tool_calling": True,
                                            "parallel_tools": True, "vision": True, "reasoning": False,
                                            "structured_output": True, "price_in": 0.8, "price_out": 4.0},
    "mock/mock-router": {"context_window": 8_192, "tool_calling": True, "parallel_tools": False,
                         "vision": False, "reasoning": False, "structured_output": False},
}

# Unknown models: assume tools work (the providers in the dropdown are tool-capable),
# no vision, a modest window, free unless priced in models.json / PAM_PRICE_<PROVIDER>.
DEFAULT_CAPS = {"context_window": 32_768, "tool_calling": True, "parallel_tools": False, "vision": False,
                "reasoning": False, "structured_output": False}

ROLES = ("strong", "fast", "subagent-default")


def _config() -> Dict[str, Any]:
    p = Path(os.getenv("PAM_MODELS_FILE") or BASE / "models.json")
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception as e:
        print(f"[models] {p.name} ignored: {e}")
        return {}


def key(provider: str, model: str) -> str:
    return f"{provider}/{model}"


def capabilities(provider: str, model: str) -> Dict[str, Any]:
    k = key(provider, model)
    caps = {**DEFAULT_CAPS, **REGISTRY.get(k, {}), **(_config().get("models", {}).get(k, {}))}
    caps["known"] = k in REGISTRY or k in _config().get("models", {})
    return caps


def price(provider: str, model: str) -> Optional[Tuple[float, float]]:
    caps = capabilities(provider, model)
    if "price_in" in caps or "price_out" in caps:
        return float(caps.get("price_in", 0.0)), float(caps.get("price_out", 0.0))
    return None


def _split(spec: str) -> Tuple[str, str]:
    provider, _, model = spec.partition("/")
    return provider, model


def resolve(role_or_spec: str, session: Tuple[str, str]) -> Tuple[str, str]:
    """A role name, "inherit", or "provider/model" → (provider, model)."""
    spec = (role_or_spec or "inherit").strip()
    if spec in ("inherit", "strong"):
        return session
    if spec in ROLES:
        from .settings import get as setting
        configured = (setting("modelRoles", {}) or {}).get(spec) or _config().get("roles", {}).get(spec) or os.getenv(f"PAM_{spec.upper().replace('-', '_')}_MODEL", "")
        return resolve(configured, session) if configured and configured != spec else session
    if "/" in spec:
        return _split(spec)
    return session


def fast_model(session: Tuple[str, str]) -> Tuple[str, str]:
    return resolve("fast", session)


def agent_model(agent: str, session: Tuple[str, str]) -> Tuple[str, str]:
    spec = _config().get("agents", {}).get(agent) or "subagent-default"
    return resolve(spec, session)


# ------------------------------------------------------------------ certification
def certifications() -> Dict[str, Any]:
    p = BASE.parent / "evals" / "certified.json"
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def certify(provider: str, model: str, passed: bool, scores: Dict[str, float], when: str) -> None:
    p = BASE.parent / "evals" / "certified.json"
    data = certifications()
    data[key(provider, model)] = {"passed": passed, "scores": scores, "at": when}
    p.write_text(json.dumps(data, indent=2) + "\n")


def is_certified(provider: str, model: str) -> bool:
    return bool(certifications().get(key(provider, model), {}).get("passed"))


def describe_all(providers: list) -> Dict[str, Any]:
    cert = certifications()
    out = {}
    for p in providers:
        for m in p.get("models", []):
            k = key(p["id"], m["id"])
            out[k] = {**capabilities(p["id"], m["id"]), "configured": p.get("configured", False),
                      "certified": cert.get(k)}
    return {"models": out, "roles": {r: "/".join(resolve(r, ("<session>", "<model>"))) for r in ROLES},
            "agents": _config().get("agents", {})}
