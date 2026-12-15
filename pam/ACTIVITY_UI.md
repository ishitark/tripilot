# TripPilot SSE contract (backend → frontend)

Base URL `http://127.0.0.1:8101`. `POST /api/chat` and `POST /api/chat/resume`
return `text/event-stream`; each frame is `data: {json}\n\n`.

## Stable events (since Bloo; unchanged)

| type | fields |
|---|---|
| `agent_start` | `agent, trace_id, thread_id, llm_provider, llm_model, engine, resumed?, langfuse` |
| `tool_call_start` | `tool, args, trace_id` |
| `tool_call_end` | `tool, result, latency_ms, trace_id` |
| `tool_call_error` | `tool, error, trace_id` |
| `text_delta` | `content, trace_id` |
| `suggestions` | `items[3], trace_id` |
| `done` | `trace_id, latency_ms, status, langfuse_url?` |

## New in TripPilot (Phase 3)

All tool/sub-agent events now carry **`id`** (LangGraph `run_id`) and **`parent_id`**
(enclosing task `run_id`, else `null`). **The frontend matches start/end by `id` only**
— never by tool name (names repeat). `started_at` (ISO) rides on starts.

| type | fields |
|---|---|
| `thinking_delta` | `id, parent_id, content, trace_id` — model reasoning chunks (Gemini `include_thoughts`). Absent entirely when the provider sends no thoughts. Never rendered as answer text. |
| `todo_update` | `id, todos:[{content,status}], trace_id` — live plan from `write_todos` (`pending`/`in_progress`/`completed`). |
| `subagent_start/end` | now with `id, parent_id` (plus existing `agent/sub_id/task`). |
| `tool_call_end` | += `sources:[{title,url}]` on research tools, `artifact:{kind,url,name}` on export/calendar tools, `trip:{trip_id,title}` on save/update. Also emitted standalone: `artifact`, `trip_update`. |
| `approval_required` | `interrupt_id, tool, args, description, trace_id` — human must act. |
| `done.status` | `complete` \| `awaiting_approval` \| `error`. `langfuse_url` when known. |
| `round_start` | legacy mock path only (`round`). |

## Resume flow

1. `done.status == "awaiting_approval"` → UI pins the approval card (from the
   last `approval_required` events).
2. User picks per interrupt → `POST /api/chat/resume`
   `{thread_id, decisions:[{type:"approve"}|{type:"edit",edited_action:{name,args}}|{type:"reject",message}]}`.
3. Server streams the **same contract** into a continued run (`agent_start.resumed=true).
4. Human decisions are scored to Langfuse (`human_approval`: approve 1 / edit .5 / reject 0).

## Frontend rules (Phase 4 implements)

- Match start/end **by `id`**; tolerate `end` without `start` and out-of-order delivery.
- Nested sub-agent steps render under their parent via `parent_id`.
- Thinking renders muted/italic, collapsed by default, never in the answer bubble.
- Errors are red rows; the run continues. Aborted streams mark running steps "Stopped".
- Approval card: tool icon + plain-English summary + editable args + Approve / Edit & approve / Reject (+reason). Sandbox bookings show a "Simulated" badge.
- Every collapsible is `<button aria-expanded aria-controls>`; motion respects `prefers-reduced-motion`.
