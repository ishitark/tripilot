"""Phase 5: Langfuse prompts/masking/scores — all offline (mocked client)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import lf_prompts as lp
from agent import prompts as hardcoded


class _FakePrompt:
    def __init__(self, text, version=7):
        self._t, self.version = text, version

    def compile(self, **kw):
        return self._t


class _FakeLF:
    def __init__(self, texts=None):
        self.texts = texts or {}

    def get_prompt(self, name, **kw):
        if name in self.texts:
            return _FakePrompt(self.texts[name])
        if kw.get("fallback"):
            return _FakePrompt(kw["fallback"], version=1)
        raise ValueError("missing")


def test_fallback_without_client():
    lp.refresh_prompts()
    t, v = lp.get_prompt_text(None, "trip-planner-main")
    assert t == hardcoded.TRIP_PLANNER_SYSTEM and v is None


def test_production_prompt_compiles_and_versions():
    lp.refresh_prompts()
    lf = _FakeLF({"trip-planner-main": "PROD TEXT"})
    t, v = lp.get_prompt_text(lf, "trip-planner-main")
    assert t == "PROD TEXT" and v == "7"


def test_missing_prompt_uses_fallback():
    lp.refresh_prompts()
    lf = _FakeLF()
    t, v = lp.get_prompt_text(lf, "booking-agent")
    assert t == hardcoded.BOOKING_AGENT


def test_load_all_keys_for_factory():
    lp.refresh_prompts()
    texts, versions = lp.load_all_prompts(None)
    assert set(texts) == {"main", "researcher", "logistics", "booking"}
    assert texts["main"].startswith("You are TripPilot")


def test_mask_redacts_pii_and_secrets():
    out = lp.mask_data(data={
        "to": "ceo@example.com",
        "args": {"api_key": "sk-abcdef1234567890", "city": "Goa"},
        "nested": ["x", "gsk_abcdefghijk1234567890"],
        "n": 3,
    })
    assert out["to"] == "[email]"
    assert out["args"]["api_key"] == "[redacted]"
    assert "api_key" in out["args"]
    assert out["args"]["city"] == "Goa"
    assert out["nested"][1] == "[redacted]"
    assert out["n"] == 3


def test_mask_password_assignment():
    masked = lp.mask_data(data="password=hunter2")
    assert masked == "password=[redacted]"
    assert "hunter2" not in masked


def test_feedback_value_mapping():
    assert lp.feedback_value(5) == 1.0 and lp.feedback_value(1) == 0.0
    assert lp.feedback_value(3) == 0.5
