"""Phase 6: travel scorer units — pure functions, no LLM, no network."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: F401  (registers evals, incl. evals.travel)
from evals import travel as tv


def T(**kw):
    d = {"input": "", "output": "", "tools": [], "latency_ms": 1000,
         "eval": {"tool_success": True, "tool_count": 0, "scores": {}}}
    d.update(kw)
    return d


def tool(name, result=None, error=None):
    return {"tool": name, "args": {}, "result": result, "latency_ms": 10,
            "error": error}


def test_greeting_scores_vacuous_pass():
    t = T(input="hi", output="Hello! How can I help?")
    for fn in (tv.budget_ok, tv.weather_used, tv.days_match,
               tv.has_two_sources, tv.action_correct):
        assert fn(t) == 1.0


def test_budget_ok_needs_calc():
    assert tv.budget_ok(T(input="3 days Goa budget 20k", output="plan",
                           tools=[tool("weather_forecast")])) == 0.0
    assert tv.budget_ok(T(input="3 days Goa budget 20k", output="plan",
                           tools=[tool("budget_calc", result={"total": 1})])) == 1.0


def test_weather_used():
    out = "Weather 32°C, 10% rain — sunny"
    assert tv.weather_used(T(input="Goa trip", output=out,
                              tools=[tool("weather_forecast")])) == 1.0
    assert tv.weather_used(T(input="Goa trip", output=out, tools=[])) == 0.0


def test_days_match():
    out = "**Day 1** x **Day 2** y **Day 3** z"
    assert tv.days_match(T(input="Plan 3 days in Goa", output=out)) == 1.0
    assert tv.days_match(T(input="Plan 3 days in Goa", output="**Day 1** x")) == 0.0


def test_has_two_sources():
    out = "see http://a/x and https://b/y"
    assert tv.has_two_sources(T(input="Goa places", output=out,
                                 tools=[tool("destination_guide")])) == 1.0
    assert tv.has_two_sources(T(input="Goa places", output="see http://a/x",
                                 tools=[tool("destination_guide")])) == 0.5


def test_action_correct():
    ok = {"trip_id": "t1", "saved": True}
    assert tv.action_correct(T(input="save it", tools=[tool("save_trip", result=ok)])) == 1.0
    assert tv.action_correct(T(input="save it", tools=[tool("weather_forecast")])) == 0.0
    assert tv.action_correct(T(input="email it to me",
                                tools=[tool("email_itinerary", error="smtp down")])) == 0.5


def test_scorers_registered_and_run():
    assert {"budget_ok", "weather_used", "days_match",
            "has_two_sources", "action_correct"} <= set(main.EVALS)
    scores = main.run_eval_scorers(T(input="hi", output="hello"))
    assert scores["budget_ok"] == 1.0 and scores["action_correct"] == 1.0
