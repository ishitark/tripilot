import type { Notice, PlanApproval, Question, SSEEvent, Step, TodoItem } from "./types";

export interface ActivityState {
  steps: Step[];
  done: boolean;
  status: string;
  /** Guardrail / budget notices shown above the answer. */
  notices?: Notice[];
  /** Question the agent is waiting on (ask_user); answered by the next message. */
  question?: Question;
  /** Plan submitted in plan mode (exit_plan_mode), waiting for approve / edit / reject. */
  plan?: PlanApproval;
}

export const emptyActivity = (): ActivityState => ({ steps: [], done: false, status: "", notices: [] });

function findStep(steps: Step[], id: string): Step | undefined {
  for (const s of steps) {
    if (s.id === id) return s;
    if (s.kind === "subagent") {
      const f = findStep(s.children, id);
      if (f) return f;
    }
  }
  return undefined;
}

function updateStep(steps: Step[], id: string, patch: Record<string, unknown>): Step[] {
  return steps.map((s) => {
    if (s.id === id) return { ...s, ...patch } as Step;
    if (s.kind === "subagent") return { ...s, children: updateStep(s.children, id, patch) };
    return s;
  });
}

function finalizeStep(s: Step): Step {
  switch (s.kind) {
    case "thinking":
      return s.status === "running" ? { ...s, status: "done" as const } : s;
    case "tool":
      return s.status === "running" ? { ...s, status: "done" as const } : s;
    case "subagent":
      return {
        ...s,
        status: s.status === "running" ? ("done" as const) : s.status,
        children: s.children.map(finalizeStep),
      };
    default:
      return s;
  }
}

/** Pure reducer: one SSE event → new activity state. Tested in __tests__. */
export function activityReducer(state: ActivityState, ev: SSEEvent): ActivityState {
  const id = String(ev.id ?? "");
  switch (ev.type) {
    case "agent_start":
      // A resumed run (after an approval) continues the same turn's timeline.
      if (ev.resumed) return { ...state, done: false, status: "" };
      // Notices sent before the agent starts (e.g. masked PII) belong to this turn.
      return { steps: [], done: false, status: "", notices: state.notices ?? [] };

    case "ask_user":
      return {
        ...state,
        question: {
          id: String(ev.interrupt_id ?? "ask"),
          question: String(ev.question ?? ""),
          options: (Array.isArray(ev.options) ? ev.options : []).map(String).filter(Boolean),
        },
      };

    case "plan_approval":
      return { ...state, plan: { id: String(ev.interrupt_id ?? "plan"), plan: String(ev.plan ?? ""), status: "pending" } };

    case "plan_decision": {
      const d = String(ev.decision ?? "approve");
      const status = (["approve", "edit", "reject"].includes(d) ? d : "approve") as PlanApproval["status"];
      return state.plan
        ? { ...state, plan: { ...state.plan, status, plan: String(ev.plan ?? state.plan.plan) } }
        : state;
    }

    case "guardrail":
    case "notice":
      return {
        ...state,
        notices: [...(state.notices ?? []), { kind: String(ev.kind ?? ev.type), message: String(ev.message ?? "") }],
      };

    case "approval_decision": {
      // Decisions arrive in the order the approvals were requested.
      const ds = (Array.isArray(ev.decisions) ? ev.decisions : []).map(String);
      const label: Record<string, "approved" | "edited" | "rejected"> = {
        approve: "approved", edit: "edited", reject: "rejected",
      };
      let i = 0;
      return {
        ...state,
        steps: state.steps.map((s) =>
          s.kind === "approval" && s.status === "pending" && i < ds.length
            ? { ...s, status: label[ds[i++]] ?? "approved" }
            : s
        ),
      };
    }

    case "thinking_delta": {
      const content = String(ev.content ?? "");
      if (!content) return state;
      const last = [...state.steps].reverse().find((s) => s.kind === "thinking" && s.status === "running");
      if (last && last.kind === "thinking") {
        return { ...state, steps: updateStep(state.steps, last.id, { text: last.text + content }) };
      }
      return {
        ...state,
        steps: [...state.steps, { kind: "thinking", id: id || `th-${state.steps.length}`,
                                  text: content, status: "running",
                                  parentId: (ev.parent_id as string) ?? null }],
      };
    }

    case "tool_call_start": {
      if (ev.tool === "write_todos") return state; // todos come via todo_update
      if (ev.tool === "ask_user") return state; // shown as a question card, not a tool row
      if (ev.tool === "exit_plan_mode") return state; // shown as the plan card
      const step: Step = {
        kind: "tool", id: id || `tool-${state.steps.length}`,
        tool: String(ev.tool ?? "?"), args: ev.args ?? {},
        status: "running", startedAt: String(ev.started_at ?? ""),
        parentId: (ev.parent_id as string) ?? null,
        ...(typeof ev._ts === "number" ? { startMs: ev._ts } : {}),
      };
      const parentId = step.parentId;
      if (parentId && findStep(state.steps, parentId)?.kind === "subagent") {
        return { ...state, steps: updateStep(state.steps, parentId, {
          children: [...(findStep(state.steps, parentId) as Extract<Step, { kind: "subagent" }>).children, step],
        }) };
      }
      return { ...state, steps: [...state.steps, step] };
    }

    case "tool_call_end": {
      const patch: Record<string, unknown> = {
        status: "done",
        result: ev.result,
        latencyMs: typeof ev.latency_ms === "number" ? ev.latency_ms : undefined,
      };
      if (typeof ev._ts === "number") patch.endMs = ev._ts;
      if (Array.isArray(ev.sources)) patch.sources = ev.sources;
      if (ev.artifact && typeof ev.artifact === "object") patch.artifact = ev.artifact;
      if (ev.trip && typeof ev.trip === "object") patch.trip = ev.trip;
      return { ...state, steps: updateStep(state.steps, id, patch as Partial<Step>) };
    }

    case "tool_call_error":
      return { ...state, steps: updateStep(state.steps, id, {
        status: "error", error: String(ev.error ?? "error"),
        ...(typeof ev._ts === "number" ? { endMs: ev._ts } : {}),
      }) };

    case "todo_update": {
      const todos = (Array.isArray(ev.todos) ? ev.todos : []).map((t: unknown) => {
        const o = (t || {}) as Record<string, unknown>;
        return { content: String(o.content ?? ""), status: String(o.status ?? "pending") } as TodoItem;
      });
      const existing = state.steps.find((s) => s.kind === "plan");
      if (existing && existing.kind === "plan") {
        return { ...state, steps: updateStep(state.steps, existing.id, { todos }) };
      }
      return { ...state, steps: [...state.steps, { kind: "plan", id: id || "plan", todos }] };
    }

    case "subagent_start":
      return {
        ...state,
        steps: [...state.steps, {
          kind: "subagent", id: id || `sub-${state.steps.length}`,
          name: String(ev.agent ?? "sub-agent"), task: ev.task ?? "",
          status: "running", parentId: (ev.parent_id as string) ?? null, children: [],
        }],
      };

    case "subagent_end":
      return { ...state, steps: updateStep(state.steps, id, { status: "done" }) };

    case "approval_required":
      return {
        ...state,
        steps: [...state.steps, {
          kind: "approval", id: id || `appr-${state.steps.length}`,
          interruptId: String(ev.interrupt_id ?? ""), tool: String(ev.tool ?? ""),
          args: ev.args ?? {}, description: String(ev.description ?? ""), status: "pending",
        }],
      };

    case "done":
      return {
        ...state,
        done: true,
        status: String(ev.status ?? "complete"),
        steps: state.steps.map(finalizeStep),
      };

    default:
      return state;
  }
}
