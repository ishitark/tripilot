# Build prompt: Travel Planner Agent (Deep Agents + Langfuse + assistant-ui)

> Paste everything below this line into Claude Code, run from `/home/dnif/rk-sdk-agent-ui`.

---

## Role and goal

You are working on an existing agent app in `pam/`. Turn it from a broad "partnership
assistant" (Bloo) into a single-purpose **travel planner agent** for a live demo to a mentor.

The user types something like **"Plan 3 days in Goa next week, budget ₹20k"** and the agent:
1. researches real places, real weather for the actual dates, routes and costs,
2. returns a day-by-day plan with a budget that adds up, with sources,
3. **performs actions**: saves and edits trips, exports PDF/.ics files, emails the
   itinerary, sets reminders and makes sandbox bookings. Anything that leaves the machine
   pauses for human approval in the UI.

Everything must be observable in Langfuse, and the UI must show the agent's work step by
step in collapsible dropdowns (the pattern used by Claude's Cowork mode), using our own
branding.

## Fixed tech stack (do NOT replace)
- **Agent:** `deepagents` 0.7.x `create_deep_agent` (primary agent + sub-agents,
  `interrupt_on`, `checkpointer`, TodoList planner), LangChain 1.x chat models.
- **Backend:** FastAPI + Uvicorn, SSE streaming, Python venv at `/tmp/pamvenv`.
- **Observability:** Langfuse (Python SDK v4, `langfuse.langchain.CallbackHandler`),
  US cloud host, keys in `pam/backend/.env`.
- **Frontend:** `pam/frontend-next/`: Next.js 14 App Router, React 18, TypeScript,
  Tailwind 3, `@assistant-ui/react` 0.10 (`useExternalStoreRuntime`), react-markdown +
  remark-gfm, lucide-react.
- **LLM:** Gemini `gemini-3.5-flash-lite` by default, OpenRouter as fallback (keys already
  resolved by `_load_key` in `main.py`). Keep the mock provider for tests.
- **Storage:** SQLite (trips DB + LangGraph checkpointer). No more JSON-file stores.

## Current code (read before changing)
- `pam/backend/main.py` (~2200 lines): tools registry (`register_tool`, `TOOLS`),
  `HookRegistry`, `lc_tools()` (wraps tools with hooks), `build_chat_model()`,
  `build_deep_agent()`, `run_deep()` (streams `astream_events` → SSE),
  `stream_legacy_events()` (mock path), `chat_endpoint()`, Langfuse helpers.
- `pam/plugins/tools/*.py`: tools loaded via `exec`. `system.py` has shell and file tools.
- `pam/frontend-next/components/pam-assistant.tsx` (~1170 lines): whole UI.
- `pam/backend/tests/test_smoke.py`: 13 passing tests. Keep them green or update them
  deliberately.
- Current SSE events: `agent_start`, `subagent_start`, `subagent_end`, `tool_call_start`,
  `tool_call_end`, `tool_call_error`, `text_delta`, `suggestions`, `done`, `round_start`.

## Working rules
- Work phase by phase, in order. At the end of each phase: run
  `/tmp/pamvenv/bin/python -m pytest pam/backend/tests -q` and
  `cd pam/frontend-next && npx tsc --noEmit`, fix failures, commit with a clear message.
- Never print or commit secrets. `.env` stays out of git.
- Prefer small modules over growing `main.py`. Match existing code style.
- When an external free API is flaky, return a clear error string from the tool (never
  raise into the agent loop) and keep a timeout ≤ 15s.
- Don't invent prices as facts: label costs "estimated" and explain the basis.

---

## Phase 0: Safety and cleanup

1. `git init` at the repo root. `.gitignore`: `node_modules/`, `.next/`, `.env`, `*.log`,
   `*.jsonl`, `threads.json`, `uploads/`, `*.db`, `__pycache__/`, `.pytest_cache/`.
   First commit = current state.
2. Remove from the agent: `plugins/tools/system.py` (shell/read_file/write_file/list_dir),
   `devresearch.py`, `dictionary`, all partnership tools (`my_program_snapshot`,
   `get_deal_status`, `research_partner`, `find_partners`, `invite_partner`,
   `create_collateral`), and the connector tools (`connector_api`, `gmail_search`,
   `slack_post`, `notion_search`). Keep the existing Gmail SMTP send code; it gets reused
   in Phase 1.
3. Delete the admin page and its endpoints: `/admin`, `/api/plugins*`, `/api/settings*`,
   `/api/connectors*`, `/api/agents*`, `/api/skills` POST/DELETE/upload, `/api/data*`.
   Remove runtime `exec` of plugin code: tools are now normal imported Python modules.
4. CORS: allow only `http://127.0.0.1:8201` and `http://localhost:8201`. Require header
   `X-PAM-Token` (value from `.env` `PAM_TOKEN`, frontend reads
   `NEXT_PUBLIC_PAM_TOKEN`) on every non-GET endpoint.
5. Bind everything to 127.0.0.1 (`next start -H 127.0.0.1 -p 8201`; root `server.js`
   → `app.listen(PORT, "127.0.0.1")`).
6. `chmod 600 pam/backend/.env`. Reject `\r`/`\n` in any value written to `.env`.
7. Add a shared `safe_get(url)` helper that resolves the host and blocks
   private/loopback/link-local IPs (SSRF guard). Every HTTP tool uses it.
8. Fix the concurrency counter leak in `chat_endpoint`: replace `_RUNNING` with an
   `asyncio.Semaphore(3)` acquired inside the generator.

## Phase 1: Tools (`pam/backend/tools/`)

Create one package with a module per group. Register each with a clear docstring and typed
args (the LLM reads these). Each tool returns compact JSON-serializable data (≤ 3k chars).

**🟢 Read tools: auto-run**
| Tool | Spec |
|---|---|
| `weather_forecast(city, start_date, days)` | Open-Meteo geocoding + `/v1/forecast?daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code&timezone=auto`. ≤ 16 days ahead; otherwise tell the agent to use `climate_typical`. |
| `climate_typical(city, month)` | Open-Meteo historical/climate API: typical temperature + rain for that month. |
| `destination_guide(place)` | Wikivoyage API (`en.wikivoyage.org/w/api.php`): sections See / Do / Eat / Get around / Stay safe, trimmed. Return the source URL. |
| `nearby_places(city, kind, limit=10)` | OpenStreetMap Overpass: kind ∈ beach, fort, museum, restaurant, market, viewpoint, temple, church. Return name, lat/lon, OSM URL. |
| `travel_distance(from_place, to_place)` | Geocode both, OSRM `router.project-osrm.org/route/v1/driving`: km + minutes. |
| `currency(amount, from_cur, to_cur)` | Keep the existing one (open.er-api.com). |
| `budget_calc(items, budget)` | items = [{category, label, amount}] → totals per category, grand total, `within_budget`, remaining. Pure Python. |

**🟡 Local actions: auto-run and logged**
| Tool | Spec |
|---|---|
| `save_trip(title, destination, start_date, days, budget, people, plan_markdown, items)` | Insert into SQLite `trips` table; returns `trip_id`. |
| `update_trip(trip_id, changes)` | Update fields or plan; keep a `trip_versions` history row. |
| `get_trip(trip_id)` / `list_trips()` | Read saved trips. |
| `create_packing_list(trip_id)` | Weather-aware checklist, stored on the trip. |
| `export_itinerary(trip_id, fmt="pdf"\|"md")` | Generate the file under `pam/backend/exports/` (use `fpdf2` for PDF), return a download URL served by `GET /api/exports/{name}` (safe filename only). |
| `create_calendar_file(trip_id)` | `.ics` with one event per day/activity (use the `icalendar` package); download URL. |

**🔴 External actions: require human approval (`interrupt_on`)**
| Tool | Spec |
|---|---|
| `email_itinerary(trip_id, to, note="")` | Gmail SMTP using `GMAIL_USER` / `GMAIL_APP_PASSWORD` from `.env`; attaches the PDF. |
| `set_reminder(trip_id, when, message)` | Store in SQLite `reminders`; a background asyncio task checks every minute and sends the email at that time. |
| `book_hotel(trip_id, area, check_in, nights, guests, max_price)` | **Sandbox only.** Returns a fake confirmation (`SBX-XXXXXX`), stored on the trip. The result must say "SIMULATED BOOKING, no payment made". |
| `book_cab(trip_id, from_place, to_place, datetime)` | Same, sandbox. |

Write pytest tests for every tool with HTTP mocked (`unittest.mock` / `respx`), plus one
live smoke test per external API marked `@pytest.mark.live` (skipped by default).

## Phase 2: Agents (`pam/backend/agent/`)

1. **Primary agent `trip_planner`:** tools = read tools + local actions + external actions;
   `TodoListMiddleware` on. System prompt rules:
   - Collect destination, dates, days, budget, people; ask ONE short question if dates or
     budget are missing, else assume sensible defaults and state them.
   - Always get weather for the real dates first and plan around it (rain → indoor).
   - Only use places returned by tools; cite sources.
   - Budget must add up (`budget_calc`) and stay within the limit, with a 10–15% buffer.
   - Delegate research to sub-agents; call actions only when the user asks (save, email,
     book, remind, export).
   - Fixed final format: 🌤 weather strip → 📅 Day sections (Morning/Afternoon/Evening,
     place + why + travel time) → 💰 budget table → 🎒 tips → 📚 sources → suggested next
     actions.
2. **Sub-agent `destination_researcher`:** tools `destination_guide`, `nearby_places`.
   Returns the best areas to stay and the top places per theme, with URLs.
3. **Sub-agent `logistics_planner`:** tools `weather_forecast`, `climate_typical`,
   `travel_distance`, `currency`, `budget_calc`. Returns the per-day weather, route order
   and cost table.
4. **Sub-agent `booking_agent`:** tools `book_hotel`, `book_cab`, with its own
   `interrupt_on`. Verify that interrupts raised inside a sub-agent reach the primary
   run. If they don't, move the booking tools to the primary agent and drop this sub-agent.
5. **Human-in-the-loop:**
   `create_deep_agent(..., interrupt_on={"email_itinerary": True, "set_reminder": True,
   "book_hotel": True, "book_cab": True}, checkpointer=AsyncSqliteSaver(...))`
   (`langgraph-checkpoint-sqlite`). Use `config={"configurable": {"thread_id": thread_id}}`.
   - After `astream_events` finishes, `state = await agent.aget_state(config)`. If
     `state.interrupts`, emit SSE `approval_required` with
     `{interrupt_id, tool, args, description}` and end the stream with
     `done {status:"awaiting_approval"}`.
   - New endpoint `POST /api/chat/resume {thread_id, decisions:[{type:"approve"} |
     {type:"edit", edited_action:{name,args}} | {type:"reject", message}]}` → resumes with
     `Command(resume={"decisions": decisions})` and streams the same SSE contract.
6. **Memory:** the checkpointer replaces `threads.json`. Keep `/api/threads` and
   `/api/threads/{id}/history`, now reading from the checkpointer + a small `threads` table
   (id, title, updated_at).
7. **Fallback model:** `primary_model.with_fallbacks([openrouter_model])`.
8. Build the agent once at startup and rebuild only when the model/provider changes (cache
   by key).

## Phase 3: SSE contract (backend → frontend)

Keep the existing events backward compatible and add:
- `id` (LangGraph `run_id`) and `parent_id` (enclosing `task` run_id or null) on all
  tool/sub-agent events; the frontend matches start/end by `id` only.
- `started_at` on starts, `latency_ms` on ends.
- `thinking_delta {id, parent_id, content}`: enable Gemini thoughts
  (`include_thoughts=True`, `thinking_budget=1024`); split reasoning blocks from text in
  `on_chat_model_stream`. If the provider sends none, emit nothing.
- `todo_update {todos:[{content,status}]}` from `write_todos` input.
- `sources [{title,url}]` on `tool_call_end` for research tools.
- `artifact {kind:"pdf"|"ics"|"md", url, name}` when an export/calendar tool succeeds.
- `trip_update {trip_id, title}` when a trip is saved or updated.
- `approval_required` (above).
- `done {trace_id, latency_ms, status:"complete"|"awaiting_approval"|"error", langfuse_url?}`.

Document the full contract in `pam/ACTIVITY_UI.md`. Add pytest cases for each event using
the mock provider (extend the mock to produce a tool call, a sub-agent and an interrupt).

## Phase 4: Frontend (assistant-ui)

Split `pam-assistant.tsx` into `components/chat/*`, `components/activity/*`,
`components/trip/*`, `lib/*`. Keep `AssistantRuntimeProvider` + `useExternalStoreRuntime`.

1. **Reducer** `lib/activity-reducer.ts` (+ vitest tests: out-of-order events, end
   without start, nested sub-agent, error, aborted stream). Builds per-message steps:
   ```ts
   type Step =
     | { kind:"thinking"; id; text; status:"running"|"done"; parentId? }
     | { kind:"tool"; id; tool; args; result?; error?; sources?; status:"running"|"done"|"error"; startedAt; latencyMs?; parentId? }
     | { kind:"subagent"; id; name; task; status:"running"|"done"; children: Step[] }
     | { kind:"plan"; id; todos:{content;status}[] }
     | { kind:"approval"; id; tool; args; status:"pending"|"approved"|"edited"|"rejected" };
   ```
2. **ActivityGroup** above every assistant answer:
   - Running: spinner + live one-line status in friendly words ("Checking Goa weather…",
     "Finding beaches…", "Planning routes…"), expanded, `aria-live="polite"`.
   - Done: auto-collapses to "Searched N sources, used M tools · 18s ▸"; click to toggle.
   - Expanded: vertical timeline (thin left line + icon nodes). Each step is its own
     collapsible row (icon · label · detail · duration):
     - Thinking (`Brain`): "Thought for 3s", muted italic text, collapsed by default.
     - Research tools (`Search`/`Globe`): "Searched: goa beaches" → source chips with
       favicon, title, domain.
     - Other tools (icon map in `lib/tool-meta.ts`: CloudSun, Car, Wallet, IndianRupee,
       MapPin, Save, FileDown, CalendarPlus, Mail, Bell, Hotel, CarTaxiFront): friendly
       label → Input (key/value table) and Output (pretty JSON/text, "Show more" after
       12 lines, copy button).
     - Sub-agent (`Bot`): "Researcher: top places in North Goa" → nested timeline.
     - Plan (`ListChecks`): live todo list (○ pending, spinner, ✓ done + strike-through).
     - Error: red dot + message; the run continues.
3. **Approval card** (inline, in the timeline and pinned above the composer while
   pending): tool icon, a plain-English summary ("Send the Goa itinerary PDF to
   x@y.com?"), editable args form, buttons **Approve** / **Edit & approve** / **Reject**
   (with reason) → `POST /api/chat/resume`, then continue streaming into the same message.
   Sandbox bookings show a "Simulated" badge.
4. **Answer:** streaming markdown (tables for the budget), blinking caret, follow-up chips
   from `suggestions` (e.g. "Make it cheaper", "Add a day", "Save & email it",
   "Book a hotel (sandbox)").
5. **Trip UI:** a weather strip (small day cards), collapsible day sections, a budget bar
   chart, download buttons for `artifact` events.
6. **Right "Trip" panel** (toggle, hidden < 1024px): current plan/todos, saved trips list
   (`/api/trips`), downloads, bookings.
7. **Message actions:** copy, 👍/👎 → `POST /api/evals/feedback {trace_id, value}`,
   "View trace" → `langfuse_url`.
8. **Rebrand:** name **"TripPilot"** (or a name the user chooses), new greeting, starter
   chips: "3 days in Goa, ₹20k", "Weekend from Mumbai under ₹10k", "5 days in Manali in
   December". Don't use Anthropic/Claude names or logos.
9. **Style:** calm, minimal, warm off-white light theme + near-black dark theme via CSS
   variables; activity text 13px muted, answer 15–16px; rounded-lg, subtle hovers, no heavy
   shadows; 150ms expand/collapse that respects `prefers-reduced-motion`; responsive to
   360px, no horizontal scroll.
10. **Robustness:** Stop button (`AbortController`, running steps show "Stopped"), backend
    offline banner, reload a thread from history (steps collapsed), memoized rows (no full
    re-render per token). Every collapsible is a `<button aria-expanded aria-controls>`.

## Phase 5: Langfuse

1. **Prompts in Langfuse Prompt Management:** `trip-planner-main`,
   `destination-researcher`, `logistics-planner`, `booking-agent`, label `production`.
   Model settings in each prompt's `config` (`model`, `temperature`). Load with
   `langfuse.get_prompt(name, label="production", fallback=<hardcoded copy>)` and
   `.compile()`; link the prompt to the generations so traces show the prompt version.
   Write a `scripts/push_prompts.py` that creates or updates them.
2. **Sessions and users:** run config metadata `langfuse_session_id=thread_id`,
   `langfuse_user_id="demo-user"`, `langfuse_tags=["trippilot", provider]`.
3. **Masking:** `Langfuse(mask=...)` that redacts API-key/token/password patterns and
   email addresses in tool I/O.
4. **Scores:** `human_approval` (1 approve / 0.5 edit / 0 reject) per interrupt, user 👍/👎
   as `user_feedback`, plus the eval scores below.
5. Return `langfuse_url` in `done` so the UI can link to the trace.

## Phase 6: Evals

1. Rule-based scorers (`backend/evals/travel.py`, run after every trace, sent as Langfuse
   scores): `budget_ok` (total ≤ budget), `weather_used` (a forecast/climate tool was called
   and the answer mentions the weather), `days_match`, `has_sources` (≥ 2 URLs),
   `action_correct` (when the user asked for an action, the right tool was called with
   valid args).
2. **Dataset** `trippilot-v1` in Langfuse: 15 trips (Goa, Manali, Jaipur, Kerala, Rishikesh,
   Udaipur, Bali, Dubai, Bangkok, …) and 5 action requests ("save it", "email it to me",
   "book a hotel near Baga under ₹3k/night").
   `scripts/run_experiment.py` runs the dataset against the current prompt version and
   records an experiment run.
3. **LLM-as-judge** evaluator in Langfuse (instructions in `pam/EVALS.md`): rubric for
   realism, usefulness and correct use of the weather (1–5).

## Phase 7: Docs and demo

1. Rewrite `pam/README.md`: what it is, the architecture diagram (agents, tools, risk tiers,
   SSE, Langfuse), setup, run commands, env vars (names only).
2. Rewrite `pam/MENTOR_QA.md` with **true** claims only (what is sandboxed, what needs
   approval, what is simulated).
3. `pam/DEMO.md`, a 5-minute script:
   1. "Plan 3 days in Goa next week, budget ₹20k" → watch the activity dropdowns live.
   2. "Make it cheaper" → memory + session in Langfuse.
   3. "Save it, export a PDF and add it to my calendar" → downloads appear.
   4. "Email it to me" → approval card → approve → email arrives.
   5. "Book a hotel near Baga under ₹3k" → sandbox booking with approval.
   6. Langfuse: graph view, sub-agents, cost/latency, prompt version, scores, dataset
      experiment comparison.
4. Run each demo prompt 5 times. Fix anything flaky. Target first answer < 20s.

## Acceptance checklist (all must pass)
- [ ] `pytest pam/backend/tests -q` green; `npx tsc --noEmit` and `next build` clean;
      vitest green.
- [ ] No shell/file/code-exec tools; no admin endpoints; CORS locked; token required;
      ports on 127.0.0.1; `.env` 600 and git-ignored.
- [ ] Goa prompt → real weather for the dates, real places with sources, budget within
      limit, 3 days.
- [ ] Activity dropdowns stream live, auto-collapse with a summary, nested sub-agents,
      inputs/outputs visible.
- [ ] Email, reminder and bookings always pause for approval; reject works; edit works.
- [ ] PDF and .ics download and open correctly.
- [ ] Langfuse shows the session grouping, prompt version, masked I/O, approval + eval
      scores, and the experiment run.
- [ ] Each phase committed to git.
