import { describe, expect, it } from "vitest";
import { activityReducer, emptyActivity } from "../activity-reducer";
import type { Step } from "../types";

function stepStatus(s: Step): string | undefined {
  switch (s.kind) {
    case "thinking":
    case "tool":
    case "subagent":
      return s.status;
    case "approval":
      return s.status;
    default:
      return undefined;
  }
}

const tool = (over: Record<string, unknown> = {}) => ({
  kind: "tool",
  id: "t1",
  tool: "web_lookup",
  args: {},
  status: "running",
} as Step);

describe("activity-reducer", () => {
  it("agent_start resets", () => {
    const s = activityReducer(
      { steps: [tool()], done: true, status: "complete" },
      { type: "agent_start" }
    );
    expect(s.steps).toEqual([]);
    expect(s.done).toBe(false);
  });

  it("out-of-order: end without start creates nothing, no crash", () => {
    const s = activityReducer(emptyActivity(), {
      type: "tool_call_end", id: "ghost", tool: "x",
    });
    expect(s.steps).toEqual([]);
  });

  it("start then end by id (not name) — repeat tool names stay distinct", () => {
    let s = activityReducer(emptyActivity(), {
      type: "tool_call_start", id: "a", tool: "web_lookup", args: { query: "1" },
    });
    s = activityReducer(s, {
      type: "tool_call_start", id: "b", tool: "web_lookup", args: { query: "2" },
    });
    s = activityReducer(s, { type: "tool_call_end", id: "b", tool: "web_lookup" });
    const [first, second] = s.steps as Extract<Step, { kind: "tool" }>[];
    expect(first.status).toBe("running");
    expect(second.status).toBe("done");
  });

  it("nested sub-agent children attach to parent", () => {
    let s = activityReducer(emptyActivity(), {
      type: "subagent_start", id: "s1", agent: "researcher", task: "t",
    });
    s = activityReducer(s, {
      type: "tool_call_start", id: "c1", tool: "web_lookup", args: {},
      parent_id: "s1",
    });
    const sub = s.steps[0];
    expect(sub.kind).toBe("subagent");
    if (sub.kind === "subagent") expect(sub.children).toHaveLength(1);
    s = activityReducer(s, { type: "tool_call_end", id: "c1", tool: "web_lookup" });
    const sub2 = s.steps[0];
    if (sub2.kind === "subagent") expect(stepStatus(sub2.children[0])).toBe("done");
  });

  it("error marks step, run continues (done still completes)", () => {
    let s = activityReducer(emptyActivity(), {
      type: "tool_call_start", id: "e1", tool: "x", args: {},
    });
    s = activityReducer(s, { type: "tool_call_error", id: "e1", tool: "x", error: "boom" });
    expect(stepStatus(s.steps[0])).toBe("error");
    s = activityReducer(s, { type: "done", status: "complete" });
    expect(s.done).toBe(true);
    expect(stepStatus(s.steps[0])).toBe("error"); // error sticks, not rewritten
  });

  it("aborted stream: done marks running steps done", () => {
    let s = activityReducer(emptyActivity(), {
      type: "tool_call_start", id: "z1", tool: "x", args: {},
    });
    s = activityReducer(s, { type: "done", status: "complete" });
    expect(stepStatus(s.steps[0])).toBe("done");
  });

  it("thinking accumulates, approval lands", () => {
    let s = activityReducer(emptyActivity(), { type: "thinking_delta", id: "m1", content: "hmm " });
    s = activityReducer(s, { type: "thinking_delta", id: "m1", content: "ok" });
    expect(s.steps).toHaveLength(1);
    expect((s.steps[0] as Extract<Step, { kind: "thinking" }>).text).toBe("hmm ok");
    s = activityReducer(s, {
      type: "approval_required", interrupt_id: "i1", tool: "book_hotel",
      args: {}, description: "d",
    });
    expect(s.steps[1].kind).toBe("approval");
  });

  it("todos create then update plan step", () => {
    let s = activityReducer(emptyActivity(), {
      type: "todo_update", id: "p1",
      todos: [{ content: "a", status: "in_progress" }],
    });
    s = activityReducer(s, {
      type: "todo_update", id: "p1",
      todos: [{ content: "a", status: "completed" }, { content: "b", status: "pending" }],
    });
    expect(s.steps).toHaveLength(1);
    const plan = s.steps[0];
    if (plan.kind === "plan") expect(plan.todos[0].status).toBe("completed");
    else throw new Error("not a plan");
  });
});
