# TripPilot — Architecture & Capabilities (2-page brief)

**What:** AI travel-planner — destination + dates + budget in, day-by-day itinerary out with real weather, real places with sources, and a budget that adds up. It also *acts*: save trips, export PDF/calendar, email, reminders, sandbox bookings (human approval required).
**Repo:** `rk-sdk-agent-ui` · **Live:** frontend `:8201` → backend `:8101` (both `127.0.0.1`) · **Stack:** Deep Agents 0.7 · FastAPI+SSE · Next.js 14 + assistant-ui · Langfuse v4 · SQLite · free-tier LLMs (Gemini/OpenRouter/Groq/Cerebras/Cohere).

## 1. Architecture

```
Next.js 14 + assistant-ui (:8201) --SSE--> FastAPI (:8101) --> Deep Agents
   ActivityGroup timeline ^                    |  trip_planner + 3 sub-agents
   ApprovalCard (approve/edit/reject) ---------+-> interrupt_on + /api/chat/resume
                                                +-- SQLite (trips.db + checkpointer)
Langfuse US: one trace per run, prompt versions, masked I/O, approval/eval scores
```

**Request flow:** `POST /api/chat` → travel-only scope gate (non-travel refused, no LLM call) → token gate (`X-PAM-Token`) → Deep Agents run (max 4 tools, 30 s/tool cap, 35 recursion limit) → SSE frames (`agent_start, thinking_delta, tool_call_start/end, text_delta, sources, artifact, trip_update, approval_required, done`) → **cap-hit rescue:** one no-tool LLM compose pass turns findings into a proper answer; raw-findings dump is last resort only (never-empty guarantee). Approvals pause via `interrupt_on`, resume into the same message. Thread memory via LangGraph checkpointer + `threads.json` (follow-ups like "make it cheaper" reuse context).

## 2. Tech stack (everything used)

| Layer | Choice | Why |
|---|---|---|
| Agent framework | Deep Agents 0.7 (LangGraph) | Sub-agent delegation + `interrupt_on` approvals + checkpointer |
| Agents | `trip_planner` + `destination_researcher`, `logistics_planner`, `booking_agent` | Parallel research, capped budgets (3–4 calls each) |
| Backend | FastAPI + Uvicorn, SSE streaming | Live timeline; `toolbase.py` registry + pre/post hooks + result cache |
| Frontend | Next.js 14, `@assistant-ui/react` 0.10, Tailwind | Chat, thinking loader, checklist timeline, approval cards, trip panel |
| Models | Gemini 3.5-flash-lite (default), OpenRouter/Groq/Cerebras/Cohere free tiers | Zero-cost; allowlist filter + fallback model retry on 429/overload |
| Data (all free, no keys) | Open-Meteo (weather), Wikivoyage/Wikipedia (guides), Overpass/OSM (nearby), OSRM (routes), Wikipedia + Serper.dev + DDG-instant-answer (web) | Serper lane wired, needs `CONN_SERPER_KEY`; anonymous scraping is captcha-blocked (tested) |
| Storage | SQLite (`trips.db`, `checkpoints.db`), JSONL traces, `runs.log` | Trips, reminders, thread memory, local audit trail |
| Observability | Langfuse v4 (sessions, prompt mgmt `production` label, masked I/O) | Every run traceable; `human_approval` + rule-eval scores |
| Quality | 287 pytest (5 live-deselected) + 33 vitest; `trippilot-v1` dataset (15 trips + 5 actions), `run_experiment.py`, judge rubric `EVALS.md` | Regression safety per change |

**24 registered tools (22 given to the agent; `gmail_send` and `page_reader` are withheld), 3 risk tiers** — 🟢 auto (weather, guide, nearby, distance, currency, budget…), 🟡 auto+logged (save/update trip, packing list, PDF/`.ics` export), 🔴 approval-gated (email, reminder, hotel/cab booking — all **sandbox `SBX-…`, SIMULATED, no money moves**). No shell/file/code-exec tools (enforced by test).

## 3. What it can do (demo script, 5 min)

1. **Plan:** *"Plan 3 days in Goa next week, budget ₹20k"* → live checklist (weather → sub-agents → budget math), auto-collapses to "Searched N sources, used M tools · Xs"; real dates, sources with links, budget table that adds up.
2. **Memory:** *"Make it cheaper"* → same thread, revised plan + budget.
3. **Files:** *"Save it, export PDF + calendar"* → saved chip + Trip panel + downloadable PDF/`.ics`.
4. **Approval (email):** *"Email it to me"* → stream pauses, inline + pinned approval card (approve / edit / reject) → sends, run completes.
5. **Approval (booking):** *"Book a hotel near Baga under ₹3k"* → SIMULATED badge → `SBX-…` confirmation.
6. **Trace:** ↗ "View trace" → Langfuse graph, latency/cost, prompt version, scores.

## 4. Guardrails & honest limits

Token auth · CORS locked to `:8201` · SSRF-guarded HTTP (privates blocked) · 3-run semaphore · image-only ≤8 MB uploads · all fares **"estimated"** + 10–15 % buffer · `.env` git-ignored. **Limits:** no live flight/hotel fares (no free API exists — Google Flights has none, Amadeus free tier is test data); weather ≤16 days else climate averages; Overpass can be slow (timeouts degrade gracefully); free-tier quotas can 429 → fallback-model retry.
