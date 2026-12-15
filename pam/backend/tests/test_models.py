"""Model roles, capability registry, certification (agent/models.py) and how runs adapt."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from agent import budgets, models


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    def _write(data):
        f = tmp_path / "models.json"
        f.write_text(json.dumps(data))
        monkeypatch.setenv("PAM_MODELS_FILE", str(f))
    return _write


def test_registry_known_unknown_and_override(cfg):
    g = models.capabilities("gemini", "gemini-3.5-flash-lite")
    assert g["known"] and g["vision"] and g["context_window"] == 1_048_576
    u = models.capabilities("openrouter", "new/model")
    assert not u["known"] and u["tool_calling"] and not u["vision"]
    cfg({"models": {"openrouter/new/model": {"vision": True, "price_in": 1, "price_out": 2}}})
    assert models.capabilities("openrouter", "new/model")["vision"]
    assert models.price("openrouter", "new/model") == (1.0, 2.0)


def test_roles_and_agents(cfg, monkeypatch):
    s = ("gemini", "gemini-3.5-flash")
    assert models.fast_model(s) == s and models.agent_model("destination_researcher", s) == s
    cfg({"roles": {"fast": "gemini/gemini-3.5-flash-lite", "subagent-default": "fast"},
         "agents": {"booking_agent": "inherit", "logistics_planner": "groq/openai/gpt-oss-20b"}})
    assert models.fast_model(s) == ("gemini", "gemini-3.5-flash-lite")
    assert models.agent_model("destination_researcher", s) == ("gemini", "gemini-3.5-flash-lite")
    assert models.agent_model("booking_agent", s) == s
    assert models.agent_model("logistics_planner", s) == ("groq", "openai/gpt-oss-20b")


def test_budget_uses_registry_price():
    b = budgets.RunBudget(provider="anthropic", model="claude-3-5-haiku-20241022", max_cost_usd=0)
    b.add_usage({"input_tokens": 1_000_000, "output_tokens": 0})
    assert b.cost_usd == 0.8 and b.peak_input == 1_000_000


def test_model_without_tools_is_refused(cfg):
    cfg({"models": {"gemini/no-tools": {"tool_calling": False}}})

    async def go():
        return [json.loads(f[6:]) async for f in main.stream_agent_events("plan goa", "t_mdl", "gemini", "no-tools")]
    evs = asyncio.run(go())
    assert "can't call tools" in "".join(e.get("content", "") for e in evs) and evs[-1]["status"] == "error"


def test_uncertified_model_refused_when_required(monkeypatch, tmp_path):
    monkeypatch.setenv("PAM_REQUIRE_CERTIFIED", "1")
    monkeypatch.setattr(models, "certifications", lambda: {})

    async def go():
        return [json.loads(f[6:]) async for f in main.stream_agent_events("plan goa", "t_mdl2", "gemini", "gemini-3.5-flash")]
    assert "eval suite" in "".join(e.get("content", "") for e in asyncio.run(go()))


class _BigPrompt:
    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=[])

    async def astream_events(self, inp, config=None, version=None):
        out = SimpleNamespace(content="ok", usage_metadata={"input_tokens": 30_000, "output_tokens": 5})
        yield {"event": "on_chat_model_end", "name": "m", "run_id": "r", "parent_ids": [], "data": {"output": out}}


def test_near_full_window_flags_compaction_and_images_dropped(monkeypatch):
    monkeypatch.setattr(main, "smart_followups", lambda *a, **k: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(main, "load_upload_images", lambda files: [{"name": "x.png", "data_url": "data:,"}])
    llm = SimpleNamespace(provider="cerebras", model="qwen-3-32b")  # 32k window, no vision

    async def go():
        return [json.loads(f[6:]) async for f in main.run_deep(_BigPrompt(), llm, "plan", "t_window", files=["f1"])]
    evs = asyncio.run(go())
    assert any(e["type"] == "notice" and "can't see images" in e["message"] for e in evs)
    assert "t_window" in main._NEEDS_COMPACT
    main._NEEDS_COMPACT.discard("t_window")


def test_models_endpoint():
    from fastapi.testclient import TestClient
    d = TestClient(main.app).get("/api/models").json()
    assert "gemini/gemini-3.5-flash-lite" in d["models"] and set(d["roles"]) == set(models.ROLES)


def test_gate_fails_on_broken_config(tmp_path):
    bad = tmp_path / "hooks.json"
    bad.write_text("{oops")
    gate = Path(__file__).resolve().parents[2] / "scripts" / "eval_gate.py"
    r = subprocess.run([sys.executable, str(gate), "--skip-tests"], capture_output=True, text=True,
                       env={**__import__("os").environ, "PAM_HOOKS_FILE": str(bad)})
    assert r.returncode == 1 and "FAIL  hooks config" in r.stdout
