# TripPilot — travel-planner agent (Deep Agents + Langfuse + assistant-ui)

Ask **"Plan 3 days in Goa next week, budget ₹20k"** and TripPilot researches
real places, checks weather for the real dates, and returns a day-by-day plan
with a budget that adds up — with sources. It can also **act**: save trips,
export PDF/`.ics`, email the itinerary, set reminders, and make **sandbox**
(simulated, never charged) hotel/cab bookings. Anything that leaves the
machine pauses for human approval in the UI.

```
Next.js 14 + assistant-ui (8201) --SSE--> FastAPI (8101) --> Deep Agents
   ActivityGroup timeline ^                 |  trip_planner + 3 sub-agents
   ApprovalCard (approve/edit/reject) ------+-> interrupt_on + /api/chat/resume
                                            +-- SQLite (trips + checkpointer)
Langfuse US: sessions, prompt versions, masked I/O, approval/eval scores
```

## Tools by risk tier

- 🟢 Read, always auto-run: `weather_forecast`, `climate_typical`,
  `destination_guide`, `nearby_places`, `travel_distance`, `currency`,
  `budget_calc`, `get_trip`, `list_trips`
- 🟡 Write: `save_trip`, `update_trip`, `create_packing_list`,
  `export_itinerary`, `create_calendar_file`
- 🔴 External send and booking: `email_itinerary`, `set_reminder`,
  `book_hotel` (sandbox), `book_cab` (sandbox)

### Modes

Each chat has a mode (the picker by the message box, `/mode <name>`,
`trippilot --mode <name>`, or `trippilot session mode <chat> <name>`):

| Mode | Write tools | Send / booking tools |
|---|---|---|
| `default` (Ask first) | ask | ask |
| `accept-writes` (Auto-save) | run | ask |
| `plan` (Plan first) | not available: research, then a plan to approve | not available |
| `autonomous` | run | run, except locked tools and `ask` rules |

A new chat starts in `permissions.defaultMode` from settings.json (TripPilot
ships `accept-writes`). `permissions.disableAutonomousMode: true` turns
autonomous off for everyone. Deny rules apply in every mode.

Which tools ask, and which are withheld, is set in `pam/backend/permissions.json`
(`allow` / `ask` / `deny`, tool globs plus argument globs such as
`email_itinerary(*@competitor.com)`; deny > ask > allow). Email, reminder and
booking tools always ask unless an `allow` rule names them exactly, and
`gmail_send` / `page_reader` can never be given to the agent. Active policy:
`GET /api/permissions` or `/permissions`.

**Always allow** on an approval card (or `always` in the CLI) saves an exact
allow rule to `permissions.local.json` (git-ignored). Tools matching a `locked`
glob, or an explicit `ask` rule, in `permissions.json` keep asking anyway.
`/permissions reset` forgets every always-allow choice.

### Settings

`pam/backend/settings.json` (team, committed) and `settings.local.json`
(this machine, git-ignored), in Claude Code's shape where it applies:
`model`, `env`, `permissions` (rules plus `defaultMode`,
`disableAutonomousMode`), `hooks`, `budgets` (`runMaxTokens`,
`runMaxCostUsd`, `runMaxSeconds`, `runMaxTools`, `threadMaxTokens`),
`guardrails` (`maskInput`), `modelRoles`, `sessionSnapshot` and `locked`.
Scopes, later wins: built-in → settings.json → settings.local.json → `PAM_*`
env vars. A key listed in `locked` keeps its settings.json value. Rules and
hooks here are added to `permissions.json` and `hooks/hooks.json`. Secrets
stay in `.env`: a settings key that looks like one is refused.
`GET /api/settings`, `trippilot settings show`.

### Reliability and context

- **Backup models**: `fallbackModels` in settings.json, tried in order when the
  main model fails (providers without a key are skipped).
- **Malformed tool calls** go back to the model as errors, at most 3 per run.
- **Sub-agents** (destination_researcher, logistics_planner, booking_agent,
  researcher, planner and Markdown agents) each get a tool-call cap and a time
  budget: `budgets.subagentMaxTools`, `budgets.subagentMaxSeconds`.
- **Old tool results** are replaced by a placeholder once the chat passes
  `context.clearToolResultsAt` tokens (the last `context.keepToolResults` stay).
- **Reminders**: the chat's mode at the start of each turn, and a nudge when the
  task list hasn't been updated for a while, are added to the system prompt for
  that call only.
- **Output styles**: `outputStyle` = `default`, `concise`, `detailed`, or a file in
  `output-styles/<name>.md`; `/style` lists and sets them.
- **Tool contract**: each tool declares `risk`, `idempotent` and `timeout` in
  `register_tool(...)`; the timeout is enforced.

### Steer, edit and branch

- A message typed while TripPilot works is queued; **Send now** adds it to the
  answer being written (before the next model call). If the run ends first, it
  goes out as the next message.
- **Edit** (pencil under your message) starts a new version from just before
  it; the original stays. The **‹ 1/2 ›** picker switches between versions.

### Session snapshot

A chat freezes its config on its first message: settings, permission rules,
hooks, the final prompts (with AGENTS.md), tool descriptions, Markdown agents,
MCP servers and a copy of the skills (`data/snapshots/<id>`). Later edits
reach new chats; an open chat keeps its snapshot until `/refresh` (or
`trippilot session refresh <chat>`), which lists what changed. Always-allow
answers, tool code and env overrides stay live. `"sessionSnapshot": false`
turns this off.

A run stops and answers from what it found when it repeats the same tool call
a third time or hits three tool errors in a row. A tool that fails three times
in a row is skipped for two minutes (circuit breaker; `GET /api/circuits`).

No shell/file/code-exec tools. All prices are **estimated**. Bookings return
`SBX-…` confirmations and always say SIMULATED.

## Safety and limits

- **Untrusted content**: results from web, guide, places and page tools get
  instruction-like text removed and an UNTRUSTED notice; a code-level prompt
  rule tells every agent to treat them as data.
- **Input masking**: card numbers, Aadhaar, PAN, PIN/OTP/CVV and keys are
  masked before the agent, the transcript or Langfuse see them.
- **Budgets** per run (tokens, estimated cost, seconds, tool calls) and per
  chat (lifetime tokens). Hitting one stops the run and answers from what was
  found so far.
- **One run per chat**: a second message waits for the first, then reports busy.
- **Retries**: busy providers are retried with backoff (honours retry-after),
  then the fallback model; a too-long chat is compacted and retried once.
- **Repeat writes**: the same booking/email/save with identical details in one
  chat returns the first result instead of acting twice.

## Rewind, fork, search, export

Each answer's **More** menu has *Fork chat from here* (a new chat with
everything up to that answer, agent memory included), *Rewind to here*
(removes your later messages and the agent's memory of them) and *Export whole
chat* (Markdown). Saved trips, emails, reminders and bookings made after that
point are not undone, and the UI says so. The sidebar search also matches
message text. API: `POST /api/threads/{id}/fork|rewind {keep_turns}`,
`GET /api/threads/search?q=`, `GET /api/threads/{id}/export?format=md|json`.

## Long-term memory

TripPilot remembers lasting facts across chats (home city, diet, who you travel
with) in `pam/backend/memories/<user>.json` (git-ignored). The agent saves them
with its `remember` tool when you state a preference; the current facts are
added to every run, so a deleted fact stops being used on the next message.
View and delete them in the Trip panel ("What I remember"), or with `/memory`,
`/remember <fact>`, `/forget <id or words>`, `/forget everything`.
API: `GET/POST /api/memory`, `PUT/DELETE /api/memory/{id}`,
`DELETE /api/memory` (purge), `GET /api/memory/export` (Markdown).
Secrets are masked before saving, near-duplicates merge, facts expire after
`PAM_MEMORY_TTL_DAYS` (default 365; 0 keeps them), at most 40 are kept.

## Background, scheduled and triggered runs

- `/background <request>` (or `POST /api/runs {message}`) runs a request
  without keeping the page open; it records to its own chat and notifies.
- `/schedule <cron> | <request>` repeats one, e.g.
  `/schedule 0 9 * * 1 | Check the weather for my saved trips` (local time).
  `/schedules`, `/unschedule <id>`, `GET/POST/DELETE /api/schedules`.
- Event triggers: `pam/backend/triggers.json` maps an event name to a prompt
  template (`$PAYLOAD`, `$<key>`); `POST /api/triggers/<name> {payload}` starts
  it. See `triggers.example.json`.
- Run monitor: `/runs`, `GET /api/runs[/<id>]`, `POST /api/runs/<id>/cancel`,
  `POST /api/runs/<id>/retry`.
- Notifications: the bell in the header (finished, needs approval, has a
  question, failed). Clicking one opens its chat, where approvals and questions
  wait in a durable checkpoint. Also fires the `Notification` hook, and emails
  `PAM_NOTIFY_EMAIL` when Gmail is configured. `PAM_SCHEDULER=0` turns the
  scheduler off.

## Models: roles, capabilities, certification

- **Roles**: `strong` = the model you pick; `fast` = titles, chips, the scope
  check, compaction, prompt hooks; `subagent-default` for sub-agents. Set them,
  and a model per sub-agent, in `pam/backend/models.json`
  (`{"roles": {"fast": "gemini/gemini-3.5-flash-lite"}, "agents": {"destination_researcher": "fast"}}`)
  or `PAM_FAST_MODEL` / `PAM_SUBAGENT_DEFAULT_MODEL`. Default: everything
  inherits the picked model.
- **Capability registry** (`agent/models.py`, overridable in models.json): context
  window, tool calling, parallel tools, vision, reasoning, structured output,
  price. A model without tool calling is refused; images are left out (with a
  notice) for models without vision; prices feed the cost budget; a chat whose
  prompt passed ~80% of the window is compacted before its next turn.
  `GET /api/models`.
- **Eval gate**: `pam/backend/.venv/bin/python pam/scripts/eval_gate.py` runs the
  tests, checks the scope rules against `evals/scope_cases.json`, validates
  skills / hooks / permissions / triggers / mcp.json, and checks the safety
  rules are in the prompts; it exits non-zero on any failure.
  `--live` also runs the real-model experiment and fails if a score drops more
  than 0.1 below `evals/baseline.json`; `--certify` records the result in
  `evals/certified.json`. `PAM_REQUIRE_CERTIFIED=1` only lets certified models
  run. `.github/workflows/eval-gate.yml` runs the offline gate in CI once the
  repo has a GitHub remote.

## MCP

**TripPilot as an MCP server**: the backend serves its tools at
`http://127.0.0.1:8101/mcp/` (streamable HTTP), so Claude, ChatGPT, Copilot or
any MCP client can use them. Send `Authorization: Bearer <PAM_TOKEN>` (or
`X-PAM-Token`). Read and trip tools are exposed with `readOnlyHint` set
correctly; email, reminder and booking tools only with
`PAM_MCP_EXPOSE_ACTIONS=1`. Results are scrubbed like inside TripPilot.

**Using other MCP servers**: list them in `pam/backend/mcp.json` (Claude Code's
`mcpServers` schema; see `mcp.example.json`). `${ENV}` values come from the
environment. Their tools appear to the agent as `mcp__<server>__<tool>`.
Only remote `http`/`sse` servers load (no `stdio` processes). Tools without
`readOnlyHint` ask for approval; `permissions.json` rules apply (e.g. deny
`mcp__maps__*`). Output is capped (`PAM_MCP_MAX_OUTPUT`, default 8000 chars)
and treated as untrusted. Servers that are down are skipped and reported.
`/mcp` or `GET /api/mcp` shows both sides; `/mcp reload` re-reads mcp.json.

## Hooks

`pam/backend/hooks/hooks.json` uses Claude Code's hook shape and event names
(`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`, `Stop`,
`SessionStart`, `SessionEnd`, `PermissionRequest`, `Notification`,
`SubagentStart`, `SubagentStop`, `PreCompact`). Matchers are regexes on the
tool name. Handler types:

- `http`: POSTs the event JSON; signed with `PAM_HOOK_SECRET`
  (`X-TripPilot-Signature: sha256=<hmac>`).
- `function`: a Python function registered with `@hook_function("name")` in
  `agent/hooks.py` (config can't import arbitrary code).
- `prompt`: the fast model checks the event against your rubric and returns
  ok / not ok.
- `command`: not run (no shell on the server); listed as unsupported.

Hooks can deny a tool call, change its input, add context for the model, block
a prompt, or make the agent continue once more after it stops. Each has a
`timeout` and `failMode` (`open` ignores errors, `closed` blocks). Shipped:
`block_disposable_email` on `email_itinerary`. Loaded hooks and problems:
`/hooks` or `GET /api/hooks`.

## Skills, instructions, commands

- Skills: `pam/backend/skills/<name>/SKILL.md` (Agent Skills spec). Shipped:
  `family-trip`, `monsoon-travel`, `budget-weekend`. The agent picks them, or
  run one on purpose with `/family-trip 4 days in Ooty with my parents`.
  Skipped files and why: `GET /api/skills/problems`.
- House rules: `pam/backend/memory/AGENTS.md` (`CLAUDE.md` also read).
  Skills and instructions are read-only for the agent.
- Commands (web and CLI): `/help`, `/cost`, `/compact [focus]`, `/clear`,
  `/skills`, `/permissions [reset]`, `/mode [default|accept-writes|plan|autonomous|reset]`,
  `/refresh`, `/model [provider/model]`, `/doctor`, `/export [json]`, `/style [name]`,
  `/hooks`, `/memory`, `/remember`, `/forget`. `/cost` shows this chat plus
  totals for today, 7 days and all time, by model.
- The agent can ask one structured question (`ask_user`); the UI shows the
  options as buttons and your next message answers it.
- **Plan mode** ("Plan first" in the mode picker, or `/mode plan`): the
  agent researches with read-only tools (no save, export, email, reminder or
  booking) and shows a plan card. Approve (or edit, then approve) to leave plan
  mode (back to the default mode) and carry it out in the same turn.
  "Send back" with a reason gets a revised plan.

## Setup

```bash
python3 -m venv /tmp/pamvenv && /tmp/pamvenv/bin/pip install -r pam/backend/requirements.txt
cd pam/frontend-next && npm install
```

Env var NAMES (values stay in files, never in chat/commits):
backend `.env`: `PAM_TOKEN`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`,
`LANGFUSE_HOST`, `GEMINI_API_KEY` (or key via opencode auth), `GMAIL_USER`,
`GMAIL_APP_PASSWORD`, `PAM_PROVIDER`, `PAM_MODEL`, `PAM_PORT`, `PAM_MAX_RUNS`.
Optional limits: `PAM_RUN_MAX_TOKENS`, `PAM_RUN_MAX_COST_USD`,
`PAM_RUN_MAX_SECONDS`, `PAM_RUN_MAX_TOOLS`, `PAM_THREAD_MAX_TOKENS`,
`PAM_THREAD_QUEUE_WAIT`, `PAM_PROVIDER_RETRIES`, `PAM_PERMISSIONS_FILE`,
`PAM_PRICE_<PROVIDER>` (USD per 1M tokens as `in,out`).
frontend `.env.local`: `NEXT_PUBLIC_PAM_API`, `NEXT_PUBLIC_PAM_TOKEN`.

## Run

```bash
setsid -f pam/backend/.venv/bin/python pam/backend/main.py   # :8101
cd pam/frontend-next && npm run build && setsid -f npx next start -H 127.0.0.1 -p 8201  # :8201
```

CLI (same backend, sessions, commands and approvals; stdlib only):

```bash
pam/cli/trippilot.py                                  # interactive chat
pam/cli/trippilot.py --continue                       # continue the last chat
pam/cli/trippilot.py -p "Plan 3 days in Goa, budget ₹20k" --output-format json
pam/cli/trippilot.py --mode default -p "Save a Goa trip"   # exits 3 when it needs approval
```

Manage extensions from the terminal (changes are validated and take effect
without a restart; invalid ones are refused and nothing is written):

```bash
alias trippilot="pam/backend/.venv/bin/python pam/cli/trippilot.py"
trippilot doctor                                   # check every extension file and MCP server
trippilot skills list | show <name> | remove <name>
trippilot skills add ./my-skill                    # folder with SKILL.md (+ references/, assets/)
trippilot mcp add maps https://maps.example/mcp --header "Authorization: Bearer \${MAPS_TOKEN}"
trippilot mcp list | tools | remove <name>
trippilot hooks add PreToolUse --matcher "book_.*" --url https://hooks.example/check --fail-mode closed
trippilot hooks add Stop --prompt "Did the answer include a budget? \$ARGUMENTS"
trippilot hooks list | functions | remove <id>
trippilot permissions allow|ask|deny|lock <rule>   # e.g. deny "mcp__maps__delete_*"
trippilot permissions list | remove deny <rule>
trippilot memory list | add "<fact>" | forget <id>
trippilot schedules add "0 9 * * 1" "Weather for my saved trips" | list | remove <id>
trippilot memory edit <id> ["new text"]            # no text: opens $EDITOR
trippilot prompt list                              # main, researcher, logistics, booking + where each comes from
trippilot prompt show main [--full]                # --full: exactly what the agent gets
trippilot prompt edit main [--local] [--file F | --text T]   # publishes a new Langfuse version; --local saves prompts/main.md
trippilot prompt reset main                        # drop the local override
trippilot instructions show | edit                 # memory/AGENTS.md house rules
trippilot tools list                               # every tool: on / asks / off, risk tier, source
trippilot tools show book_hotel                    # description and arguments
trippilot tools edit weather_forecast              # change what the model is told about it (tools.json)
trippilot tools reset weather_forecast
trippilot tools disable currency | enable currency # take a tool away from the agent / give it back
trippilot tools ask currency | auto currency       # require approval first / run without asking
trippilot settings show                            # merged settings, sources, locked keys, problems
trippilot settings set permissions.defaultMode default [--local]
trippilot settings set budgets.runMaxTools 6 --local
trippilot settings unset budgets.runMaxTools --local
trippilot settings edit [--local]                  # opens $EDITOR; invalid JSON or values are refused
trippilot session show <chat>                      # its mode, snapshot, and what changed since
trippilot session refresh <chat>                   # move it to the latest config
trippilot session mode <chat> accept-writes        # or default | plan | autonomous | reset
```

### Extensions as Markdown files (share them like Claude Code's .claude/)

Agents, tools, MCP servers, hooks and skills can each be one `.md` file:
YAML frontmatter for the settings, the body for the prompt or notes.

```bash
trippilot add pam/extensions-example          # a folder: agents/ tools/ mcp/ hooks/ skills/
trippilot add ./visa-checker.md               # one file (kind from `type:` or its folder)
trippilot add ./notes.md --as agent           # say the kind when the file doesn't
trippilot export agent visa-checker -o visa-checker.md   # share it; `trippilot add` installs it elsewhere
trippilot agents list | show <name> | remove <name>
trippilot tools remove <name>                 # tools that came from .md files
```

| Kind | Frontmatter | Body |
|---|---|---|
| `agent` | `name`, `description`, `tools` (optional), `model` (inherit, fast, provider/model) | the sub-agent's system prompt |
| `tool` | `name`, `description`, `method`, `url` with `{params}`, `params`, `headers` (`${ENV}`), `risk` | notes added to the description |
| `mcp` | `name`, `url`, `transport`, `headers`, `disabled` | notes |
| `hook` | `event`, `matcher`, `handler` (prompt, http, function), `url`/`function`, `timeout`, `fail_mode` | the rubric for prompt hooks |
| `skill` | Agent Skills `SKILL.md` | the skill |

Examples of each are in `pam/extensions-example/`; the full formats are in
`pam/backend/agent/md_ext.py`. Markdown agents become sub-agents the main agent
can delegate to (with only the tools they list, read tools by default, and the
same approvals). Markdown tools are HTTP calls through the SSRF-guarded fetcher;
their output is treated as untrusted, and `risk` other than `read` asks for
approval. Installed files live in `pam/backend/agents/` and `pam/backend/http_tools/`.
Invalid files are refused with the reason; adding the same thing twice is refused
unless you pass `--force` (identical hooks are never duplicated).

Tool descriptions you edit live in `pam/backend/tools.json` and apply to MCP
tools too. On/off and ask/auto are permission rules in `permissions.json`.
`gmail_send` and `page_reader` can't be turned on. New tools still come from
code (`pam/backend/tools/`) or an MCP server (`trippilot mcp add`).

Prompt precedence: local override (`pam/backend/prompts/<key>.md`) > Langfuse
production version > built-in copy. The safety, question and memory rules, the
answer style and AGENTS.md are always added in code, so an edit can't remove
them. Prompt and AGENTS.md edits reach every chat on its next message.

Add `--json` to any of them for machine-readable output. They call
`/api/admin/*` (token-gated) on the backend.

Headless runs never approve on their own: they exit with code 3 (approval
needed) or 4 (question asked). Answer a question with `--resume <thread> -p "…"`,
decide an approval with `--resume <thread> --decide approve|reject`, or pass
`--on-approval approve|reject` up front.

Checks: `/tmp/pamvenv/bin/python -m pytest pam/backend/tests -q -m "not live"`
(~20 s) · `cd pam/frontend-next && npx tsc --noEmit && npx vitest run && npx next build`.

Langfuse: `pam/scripts/push_prompts.py` (4 production prompts),
`pam/scripts/seed_dataset.py` (`trippilot-v1`, 15+5), EVALS.md (judge rubric),
`pam/scripts/run_experiment.py --provider mock|gemini` → `pam/evals/last_run.json`.
Demo script: `pam/DEMO.md`. SSE contract: `pam/ACTIVITY_UI.md`.
