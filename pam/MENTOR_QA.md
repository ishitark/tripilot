# TripPilot mentor Q&A (true claims only)

## What is it?
A single-purpose travel-planner demo: destination + dates + budget in,
day-by-day plan with real weather, real places with sources, and a budget
that adds up. Stack: Deep Agents 0.7.x, FastAPI+SSE, Next.js+assistant-ui,
Langfuse v4, SQLite.

## Agents?
Primary `trip_planner` + 3 sub-agents: `destination_researcher` (guide +
nearby places), `logistics_planner` (weather/routes/costs), `booking_agent`
(sandbox bookings, own interrupt gate). TodoList planner on.

## What needs my approval?
`email_itinerary`, `set_reminder`, `book_hotel`, `book_cab` — via
`interrupt_on`. UI shows an approval card (approve / edit & approve / reject
with reason); the run resumes into the same message. Reject/edit mapped to
`human_approval` scores 0 / 0.5 / 1.

## What is simulated?
`book_hotel` / `book_cab` return `SBX-…` confirmations. No payment, no real
reservation — the UI badges them SIMULATED and the answer says so.

## What is estimated?
All prices. Costs come from `budget_calc` on agent-assembled items, labeled
"estimated" with a 10–15% buffer. We do not have live hotel/flight fares.

## Memory?
Per-thread LangGraph checkpointer (SQLite) — follow-ups like "make it
cheaper" reuse the same thread. No cross-thread user memory.

## Observability?
Every run = one Langfuse trace (tag `trippilot` + provider), session =
thread id, user `demo-user`. Prompt versions pinned in run metadata; prompts
managed in Langfuse (`trip-planner-main` etc., label `production`). Tool I/O
masked (emails, keys, passwords redacted). Scores: rule evals
(budget_ok/weather_used/days_match/has_two_sources/action_correct),
`human_approval`, `user_feedback` (👍/👎).

## Safety?
Token gate (`X-PAM-Token`), CORS locked to :8201, 127.0.0.1 binding,
SSRF-guarded HTTP helper, 3-run semaphore, no shell/file/code-exec tools,
`.env` 600 + git-ignored. Offline flight mode is NOT a thing here — the
agent needs the backend + LLM.

## Evals?
`trippilot-v1` dataset (15 trips + 5 actions) + `run_experiment.py`
(mock smoke or `--provider gemini` real run). Judge rubric in EVALS.md.

## Honest limits?
Weather ≤ 16 days ahead else climate averages; OSM/Overpass can be slow;
free-tier LLM quotas/429s fall back across providers; first answer target
< 20s but multi-tool plans can take longer; dark theme covers base surfaces
(chat cards stay light).
