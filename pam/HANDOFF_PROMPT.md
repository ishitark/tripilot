# Handoff prompt: finish TripPilot (Phase 4 → 7)

> Paste everything below this line into a NEW Claude Code session started in
> `/home/dnif/rk-sdk-agent-ui`.

---

You are continuing an in-progress project. A previous session ran out of context. Do not
restart from scratch and do not redo finished phases.

## 1. Read first (in this order)
1. `pam/BUILD_PROMPT.md`: the full spec (stack, tools, agents, SSE, UI, Langfuse, evals,
   demo, acceptance checklist). It is the source of truth.
2. `pam/ACTIVITY_UI.md`: the SSE contract the backend already emits.
3. `git log --oneline`: phases 0–3 are committed.
4. `pam/frontend-next/lib/types.ts`, `lib/activity-reducer.ts`, `components/activity/*`,
   `components/chat/*`: the half-done Phase 4 work (uncommitted).

## 2. Project in one paragraph
TripPilot is a travel-planner agent ("Plan 3 days in Goa next week, budget ₹20k") for a
mentor demo. **Fixed stack, do not replace:** Deep Agents 0.7.x (primary `trip_planner` +
sub-agents `destination_researcher`, `logistics_planner`, `booking_agent`; `interrupt_on`
approval for email/reminder/bookings; SQLite checkpointer), FastAPI + SSE backend, Langfuse
v4 for observability, Next.js 14 + `@assistant-ui/react` 0.10 frontend. The agent performs
actions: save/update trips, PDF/.ics export, and email, reminders and **sandbox** bookings
that need human approval.

## 3. Current state (verified 2026-10-13)

**Done and committed: Phases 0–3**
- Phase 0 `b7882bc`: token gate (`X-PAM-Token`), CORS locked to :8201, SSRF-safe HTTP
  helper, semaphore, no plugin exec, admin page removed, 127.0.0.1 binding.
- Phase 1 `33137b1`: `pam/backend/tools/` (weather, places, money, trips, exports,
  actions, db), SQLite `trips.db`, `/api/exports/{name}`.
- Phase 2 `1b1ee61`: `pam/backend/agent/` (`factory.py`, `prompts.py`), interrupt +
  `POST /api/chat/resume`, `checkpoints.db`, fallback models.
- Phase 3 `02d5472` / `35e1f9b`: SSE `id/parent_id`, `thinking_delta`, `todo_update`,
  `sources`, `artifact`, `trip_update`, `approval_required`, `done.status`, `langfuse_url`.
  Tests in `pam/backend/tests/test_sse.py`.
- Backend tests: **44 passed, 1 skipped, 5 live deselected**.

**Phase 4 (frontend): ~35%, UNCOMMITTED, currently BROKEN**
- Exists (untracked): `lib/types.ts`, `lib/activity-reducer.ts` (+ `lib/__tests__/`,
  8 vitest tests passing), `lib/api.ts` (sends the token header), `lib/tool-meta.ts`,
  `components/activity/{ActivityGroup,TimelineStep,ApprovalCard}.tsx`,
  `components/chat/{ChatContext,Messages}.tsx`, `vitest.config.ts`; `package.json` gained
  vitest + a `"test": "vitest run"` script.
- `npx tsc --noEmit` reports **16 errors**:
  - `components/chat/Messages.tsx` (555 lines) contains a **half-written duplicate** of its
    own functions: `PamUserMessage`, `PamAssistantMessage`, `MdBody`, `useAssistantText`,
    `MsgActions` are defined twice (first copy ~lines 20–240, second copy from ~line 413).
    Keep ONE correct version of each (compare both; keep the newer/more complete logic)
    and delete the rest.
  - `lib/activity-reducer.ts` lines ~124 and ~128 and `lib/__tests__/activity-reducer.test.ts`
    lines 56–75: access `.status` on `Step`, but the `plan` variant has no `status`, and the
    `approval` variant's status union ("pending"|"approved"|"edited"|"rejected") doesn't
    match `StepStatus`. Fix with proper narrowing (`"status" in s` / switch on `kind`) or a
    helper `stepStatus(s)`. Don't loosen the types to `any`.
- **Not wired yet:** `app/page.tsx` still renders the OLD `components/pam-assistant.tsx`
  (1094 lines, "Bloo / partnership assistant" branding). The new components aren't used
  anywhere.

**Phase 5 (Langfuse): ~15%.** Only `langfuse_session_id` / `langfuse_user_id` are set in
the run config (`main.py` ~line 1377). Prompt management, masking, approval and feedback
scores, and the `langfuse_url` link in the UI are still to do.

**Phases 6 (evals) and 7 (docs + demo): not started.**

## 4. What to do now, in order

### Step A: Get the frontend green and commit (do this first)
1. Fix the 16 TS errors as described above.
2. `cd pam/frontend-next && npx tsc --noEmit && npx vitest run && npx next build`: all
   must pass.
3. Commit: "Phase 4a: activity reducer, timeline + approval components, chat context (tsc/vitest green)".

### Step B: Finish Phase 4 (see BUILD_PROMPT.md, "Phase 4: Frontend")
1. Wire `app/page.tsx` to a new top-level component built from `ChatProvider` +
   `ThreadView` + `ActivityGroup` (keep `AssistantRuntimeProvider` +
   `useExternalStoreRuntime`). The SSE parsing must feed `activity-reducer` per assistant
   message and handle every event in `ACTIVITY_UI.md`.
2. Approval flow end to end: `approval_required` → `ApprovalCard` (inline + pinned above
   the composer) → Approve / Edit & approve / Reject → `POST /api/chat/resume` → keep
   streaming into the SAME assistant message. Sandbox bookings show a "Simulated" badge.
3. ActivityGroup behavior: live status line while running; auto-collapse to
   "Searched N sources, used M tools · Xs" when done; nested sub-agents; thinking collapsed;
   tool input/output with "Show more" + copy; source chips; live todo list.
4. Trip UI: weather strip, collapsible day sections, budget bar chart, download buttons
   for `artifact` events, right "Trip" panel (toggle, hidden < 1024px) with saved trips,
   downloads and bookings.
5. Message actions: copy, 👍/👎 → `POST /api/evals/feedback {trace_id, value}`,
   "View trace" → `langfuse_url`.
6. Rebrand everywhere to **TripPilot**: remove every "Bloo"/"partnership" string (old
   greeting, sidebar, placeholders, disclaimer). Starter chips: "3 days in Goa, ₹20k",
   "Weekend from Mumbai under ₹10k", "5 days in Manali in December".
7. Stop button (AbortController), backend-offline banner, reload a thread from history,
   memoized rows, accessible collapsibles (`aria-expanded`, `aria-controls`,
   `aria-live`). Light and dark themes, responsive to 360px.
8. Once the new UI works, delete the old `components/pam-assistant.tsx` and
   `pam/frontend/` (old static clone) if nothing imports them.
9. Verify in the browser (backend :8101, frontend :8201) with the Goa prompt and the
   approval flow (ask it to "email it to me" or "book a hotel near Baga under ₹3k").
   Then tsc + vitest + build, then commit "Phase 4b: …".

### Step C: Phase 5, Langfuse (BUILD_PROMPT.md "Phase 5")
- Prompts `trip-planner-main`, `destination-researcher`, `logistics-planner`,
  `booking-agent` in Langfuse Prompt Management (label `production`, model settings in
  `config`), loaded with `get_prompt(..., fallback=<copy from agent/prompts.py>)`, linked
  to generations. Add `pam/scripts/push_prompts.py`.
- `Langfuse(mask=...)`: redact key/token/password patterns and emails.
- Scores: `human_approval` (1 / 0.5 / 0 for approve / edit / reject), `user_feedback`;
  tags `["trippilot", provider]`. `langfuse_url` in `done`.
- Tests with Langfuse mocked. Commit.

### Step D: Phase 6, Evals
- `pam/backend/evals/travel.py`: `budget_ok`, `weather_used`, `days_match`,
  `has_sources`, `action_correct`, run after every trace and sent as Langfuse scores.
  Unit tests.
- Dataset `trippilot-v1` (15 trips + 5 action requests) + `pam/scripts/run_experiment.py`;
  LLM-as-judge rubric in `pam/EVALS.md`. Commit.

### Step E: Phase 7, Docs + demo
- Rewrite `pam/README.md` (architecture, risk tiers, setup, run, env var NAMES only) and
  `pam/MENTOR_QA.md` (true claims only: what's sandboxed, what needs approval, what's
  simulated). Create `pam/DEMO.md` (5-minute script from BUILD_PROMPT.md).
- Run each demo prompt 5×, fix flakiness, aim for first answer < 20s.
- Walk the **Acceptance checklist** at the end of BUILD_PROMPT.md and report each item.
  Commit.

## 5. Environment and commands
- Python venv: `/tmp/pamvenv/bin/python`. Backend tests (≈2.5 min):
  `/tmp/pamvenv/bin/python -m pytest pam/backend/tests -q -m "not live"`
- Restart backend: `setsid -f /tmp/pamvenv/bin/python pam/backend/main.py` (port 8101).
- Frontend: `cd pam/frontend-next && npm run build && setsid -f npx next start -H 127.0.0.1 -p 8201`.
- Frontend checks: `npx tsc --noEmit`, `npx vitest run`, `npx next build`.
- Secrets: `pam/backend/.env` (Langfuse, Gemini/OpenRouter, `PAM_TOKEN`, Gmail).
  `pam/frontend-next/.env.local` (`NEXT_PUBLIC_PAM_API`, `NEXT_PUBLIC_PAM_TOKEN`). Never
  print or commit secret values.

## 6. Rules
- **Only one session should edit this repo at a time.** Check `git status` first; if
  unexpected changes appear mid-work, stop and ask the user.
- No global git identity is set. Commit with
  `git -c user.name=rk -c user.email=rk@local commit ...` (same author as earlier phases).
  End commit messages with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Housekeeping in the first commit: add `*.db-shm`, `*.db-wal`, `.env.local`, `exports/`,
  `hooks.log` to `.gitignore`, and `git rm --cached` `pam/backend/checkpoints.db-shm`,
  `pam/backend/checkpoints.db-wal` and `pam/frontend-next/.env.local` (keep the files on
  disk).
- Commit after each step (A–E) only when its checks are green. Report failures honestly
  with the output.
- Stay inside the fixed stack. Don't add shell/file/code-exec tools. Every external
  action must pause for approval. Label bookings as SIMULATED and prices as estimated.
- When finished, give a short report: what's done, check results, anything skipped, and how
  to run the demo.
