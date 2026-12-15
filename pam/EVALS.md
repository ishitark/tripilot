# TripPilot evals (Phase 6)

## Rule scorers (`pam/backend/evals/travel.py`, 0..1, auto-run every trace → Langfuse)

| Scorer | Pass condition |
|---|---|
| `budget_ok` | Budget stated → `budget_calc` ran clean. No budget stated → 1.0. |
| `weather_used` | `weather_forecast`/`climate_typical` ran AND the answer shows weather (temp/rain/sunny). Tool without mention → 0.5. |
| `days_match` | Plan covers exactly the requested N days (`Day N` markers). Off by one → 0.5. No count asked → 1.0. |
| `has_two_sources` | Researched answer cites ≥ 2 URLs (1 → 0.5, 0 → 0). Nothing researched → 1.0. |
| `action_correct` | Asked action (save/email/book/remind/export/calendar/pack/update) ran the right tool cleanly. Errored → 0.5, missing → 0. No action asked → 1.0. |

Greetings and non-travel chats score vacuous 1.0. (The older generic
`has_sources` scorer is unchanged; the travel variant is `has_two_sources`.)

## Dataset + experiment

- Langfuse dataset **`trippilot-v1`**: 15 trips + 5 action requests.
- Seed: `/tmp/pamvenv/bin/python pam/scripts/seed_dataset.py`
- Run: `/tmp/pamvenv/bin/python pam/scripts/run_experiment.py [--provider mock|gemini]`
  → `pam/evals/last_run.json` (per-item status/tools/scores + averages).
- Mock baseline (2026-10-13): budget_ok 0.2, weather_used 0.0, days_match 0.35,
  has_two_sources 1.0, action_correct 0.75 — expected: mock answers are stubs,
  not real plans. Re-run with `--provider gemini` for the true experiment
  (costs time; ~20 real agent runs).

## LLM-as-judge (create in Langfuse dashboard → Evaluators)

Name: `trip-quality-judge`. Model: `google/gemini-3.5-flash-lite`.
Apply to traces with tag `trippilot`, sampling 1.0.

```
Score this TripPilot travel answer 1-5 on each axis. Return JSON only:
{"realism": n, "usefulness": n, "weather_use": n}

realism: places/routes/costs sound real and sourced (5) vs invented (1).
usefulness: day-by-day plan a traveler can follow, budget adds up (5) vs vague (1).
weather_use: real-date weather shaped the plan, rain has indoor alternatives (5)
  vs no weather or generic climate filler (1).

Input: the user request + assistant answer + tool list.
```
