# TripPilot

A travel-planner agent. Ask "Plan 3 days in Goa next week, budget ₹20k" and it
looks up real places, checks the weather for the actual dates, and returns a
day-by-day plan with a budget that adds up and cites its sources. It can also
act: save trips, export PDF or `.ics`, email the itinerary, set reminders, and
make sandbox hotel and cab bookings. Bookings are SIMULATED (`SBX-…` ids, no
money moves). Any action that leaves the machine pauses for your approval.

**Live demo:** [tripilot-demo.vercel.app](https://tripilot-demo.vercel.app/). The hosted preview is available now; see [`docs/DEPLOY.md`](docs/DEPLOY.md) for deployment architecture and limitations.

## Live demo and video

[Open the live TripPilot demo](https://tripilot-demo.vercel.app/)

[![TripPilot showcase video preview](media/tripilot-showcase-poster.png)](media/tripilot-showcase.mp4)

[Watch or download the full showcase video](media/tripilot-showcase.mp4).


## Architecture

```
Next.js 14 + assistant-ui  --SSE-->  FastAPI  -->  Deep Agents (LangGraph)
pam/frontend-next (:8201)            pam/backend (:8101)
  activity timeline                    trip_planner + sub-agents
  approval cards  ---- resume ------>  interrupt_on approvals
                                       SQLite: trips.db + checkpoints.db
                                       /mcp: tools as an MCP server
Langfuse: traces, sessions, prompt versions, approval and eval scores
```

- **Backend** (`pam/backend`): FastAPI streams each run as Server-Sent Events.
  Chat state is kept in a SQLite LangGraph checkpointer (`checkpoints.db`), so
  a run paused for approval resumes from the same point. Trips live in
  `trips.db`. Both files are created on first start.
- **Frontend** (`pam/frontend-next`): Next.js 14 with assistant-ui. It renders
  tool calls, sub-agents and the plan as a live timeline, and shows an
  approve / edit / reject card when the agent wants to act.
- **Tools**: 24 registered tools, 22 of them given to the agent
  (`gmail_send` and `page_reader` are withheld). There are no shell, file or
  code-execution tools, and a test enforces that.
- **MCP server**: the backend serves its tools at `/mcp/` (streamable HTTP)
  for Claude, ChatGPT or any MCP client. Email, reminder and booking tools are
  only exposed with `PAM_MCP_EXPOSE_ACTIONS=1`. It can also use other MCP
  servers listed in `pam/backend/mcp.json`.
- **Langfuse**: every run is traced with masked input/output; prompts are
  versioned there, and human approvals and rule-based eval scores are attached
  to traces.

More detail: [`pam/README.md`](pam/README.md), [`pam/ARCHITECTURE.md`](pam/ARCHITECTURE.md),
[`pam/EVALS.md`](pam/EVALS.md).

## Guardrails and approvals

- **Risk tiers.** Read tools (weather, guides, places, distance, currency,
  budget) run automatically. Write tools (save/update trip, packing list,
  exports) run and are logged. Email, reminders and bookings stop for approval.
- **Approval flow.** The agent pauses with LangGraph `interrupt_on`; the UI
  shows the exact arguments, and you approve, edit or reject. The run then
  continues through `/api/chat/resume` from the saved checkpoint.
- **Policy file.** `pam/backend/permissions.json` holds allow / ask / deny
  rules with argument globs (deny beats ask beats allow). Per-chat modes range
  from "ask first" to "autonomous"; deny rules apply in every mode.
- **Scope guard.** Off-topic requests (coding, trivia, jailbreaks) are refused
  by rules first, then a fast classifier.
- **Untrusted content.** Web and place results have instruction-like text
  stripped and are marked UNTRUSTED. Card numbers, Aadhaar, PAN, OTPs and keys
  are masked before the model or Langfuse see them.
- **Budgets.** Each run is capped on tokens, estimated cost, seconds and tool
  calls. Hosted demo mode adds a shared access token, per-IP rate limits, a
  global daily cap, simulated email, and closes admin, upload and MCP routes
  (see [`pam/HOSTING_DEMO.md`](pam/HOSTING_DEMO.md)).

## Evals

- **Eval gate** (`pam/scripts/eval_gate.py`): runs the offline backend tests,
  checks the scope rules against `pam/evals/scope_cases.json`,
  validates skills, hooks, permissions, triggers and `mcp.json`, and confirms
  the safety rules are appended to the agent prompts. It exits non-zero on any
  failure. `--live` adds a real-model experiment and fails if a score drops
  more than 0.1 below `pam/evals/baseline.json`.
- **Datasets** (Langfuse): `trippilot-v1` (15 trips + 5 action requests,
  scored on budget, weather use, day count, sources and correct action) and
  `trippilot-scope-v1` (46 allow/refuse cases).

## Quick start

Needs Python 3.12 and Node 18.17 or newer (checked with Python 3.12 and Node 24).

```bash
# backend
python3 -m venv pam/backend/.venv
pam/backend/.venv/bin/pip install -r pam/backend/requirements.txt
cp pam/backend/.env.example pam/backend/.env    # then fill in the keys you use
pam/backend/.venv/bin/python pam/backend/main.py # http://127.0.0.1:8101

# frontend (another terminal)
cd pam/frontend-next
npm install
npm run dev                                       # http://127.0.0.1:8201
```

The default model is Gemini Flash-Lite (`GEMINI_API_KEY`). The `mock`
provider runs without any model key. Other key names are listed in
`pam/backend/.env.example`.

## Tests and evals

```bash
cd pam/backend && .venv/bin/python -m pytest -q   # live tests are deselected by default
pam/backend/.venv/bin/python pam/scripts/eval_gate.py            # from the repo root
cd pam/frontend-next && npx vitest run
```

Last local run (hosting prep): backend 287 passed, 5 live deselected;
eval gate 8/8 checks passed (offline; scope rules decide 30 of 46 cases, the
rest go to the classifier); frontend 33 passed. Run the backend tests without
`DEMO_MODE` set: the tests assume local mode.

## Deploy

Free hosting with the backend on Render and the frontend on Vercel Hobby:
[`docs/DEPLOY.md`](docs/DEPLOY.md). The Render blueprint is `render.yaml`.
