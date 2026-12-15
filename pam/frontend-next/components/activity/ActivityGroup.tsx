"use client";

import React, { memo, useEffect, useMemo, useState } from "react";
import type { ActivityState } from "@/lib/activity-reducer";
import type { Step } from "@/lib/types";
import { toolLabel } from "@/lib/tool-meta";
import { hasPendingApproval } from "@/lib/parts";

const RESEARCH_TOOLS = new Set([
  "destination_guide", "nearby_places", "web_lookup", "page_reader",
]);

function countTools(steps: ActivityState["steps"]): number {
  let n = 0;
  const walk = (ss: ActivityState["steps"]) => {
    for (const s of ss) {
      if (s.kind === "tool") n++;
      if (s.kind === "subagent") walk(s.children);
    }
  };
  walk(steps);
  return n;
}

function collectSources(steps: ActivityState["steps"]): { title: string; url: string }[] {
  const out: { title: string; url: string }[] = [];
  const seen = new Set<string>();
  const walk = (ss: ActivityState["steps"]) => {
    for (const s of ss) {
      if (s.kind === "tool" && s.sources) {
        for (const src of s.sources) {
          if (src.url && !seen.has(src.url)) {
            seen.add(src.url);
            out.push(src);
          }
        }
      }
      if (s.kind === "subagent") walk(s.children);
    }
  };
  walk(steps);
  return out;
}

function domainOf(url: string): string {
  try { return new URL(url).hostname.replace(/^www\./, ""); }
  catch { return url; }
}

function liveLine(steps: ActivityState["steps"]): string {
  const flat: Step[] = [];
  const walk = (ss: Step[]) => {
    for (const s of ss) {
      flat.push(s);
      if (s.kind === "subagent") walk(s.children);
    }
  };
  walk(steps);
  const running = flat.filter(
    (s) => s.kind !== "plan" && s.kind !== "approval" && "status" in s && s.status === "running"
  );
  const last = running[running.length - 1];
  if (!last) return "Working…";
  if (last.kind === "tool") return toolLabel(last.tool, last.args) + "…";
  if (last.kind === "thinking") return "Thinking…";
  if (last.kind === "subagent") return `${last.name}: working…`;
  return "Working…";
}

/* ─── Single checklist row ───────────────────────────────────── */
function CheckRow({
  state,
  children,
}: {
  state: "running" | "done";
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-2.5 text-[13px]">
      {state === "done" ? (
        <span className="mt-0.5 shrink-0 text-[11px] text-emerald-500">✓</span>
      ) : (
        <span className="mt-1 flex shrink-0 items-center gap-0.5">
          <span className="typing-dot h-1.5 w-1.5 rounded-full bg-orange-400" />
          <span className="typing-dot h-1.5 w-1.5 rounded-full bg-orange-400" style={{ animationDelay: "180ms" }} />
          <span className="typing-dot h-1.5 w-1.5 rounded-full bg-orange-400" style={{ animationDelay: "360ms" }} />
        </span>
      )}
      <div className="min-w-0 flex-1 text-neutral-600 dark:text-neutral-300">{children}</div>
    </div>
  );
}

/* ─── ActivityGroup ──────────────────────────────────────────── */
export const ActivityGroup = memo(function ActivityGroup({
  activity,
  elapsed,
  model,
  children,
}: {
  activity: ActivityState;
  elapsed: number;
  model?: string;
  /** The step rows — assistant-ui chain-of-thought parts (tool UIs, reasoning). */
  children?: React.ReactNode;
}) {
  const [open, setOpen] = useState(true);
  const awaitingUser = hasPendingApproval(activity);
  const running = !activity.done;
  const tools = useMemo(() => countTools(activity.steps), [activity.steps]);
  const allSources = useMemo(() => collectSources(activity.steps), [activity.steps]);
  const sources = useMemo(() => allSources.slice(0, 4), [allSources]);
  const extraSources = allSources.length - sources.length;
  const live = useMemo(() => liveLine(activity.steps), [activity.steps]);

  const researchRan = useMemo(() => {
    const walk = (ss: Step[]): boolean =>
      ss.some(
        (s) =>
          (s.kind === "tool" && RESEARCH_TOOLS.has(s.tool)) ||
          (s.kind === "subagent" && walk(s.children))
      );
    return walk(activity.steps);
  }, [activity.steps]);

  const researchRunning = useMemo(() => {
    const walk = (ss: Step[]): boolean =>
      ss.some(
        (s) =>
          (s.kind === "tool" && RESEARCH_TOOLS.has(s.tool) && s.status === "running") ||
          (s.kind === "subagent" && (s.status === "running" || walk(s.children)))
      );
    return walk(activity.steps);
  }, [activity.steps]);

  // Collapse to the summary line when finished — unless an approval is waiting inside.
  useEffect(() => {
    if (activity.done) setOpen(awaitingUser);
  }, [activity.done, awaitingUser]);

  if (activity.steps.length === 0) return null;

  const summary = awaitingUser
    ? "Waiting for your approval"
    : running
    ? live
    : [`Used ${tools} tool${tools === 1 ? "" : "s"}`, allSources.length ? `${allSources.length} source${allSources.length === 1 ? "" : "s"}` : ""]
        .filter(Boolean).join(" · ");

  return (
    <div className="overflow-hidden rounded-2xl border border-black/[0.08] dark:border-white/10 bg-neutral-50/80 dark:bg-white/[0.04] shadow-sm">
      {/* Header */}
      <button
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2.5 px-4 py-3 text-left transition hover:bg-neutral-100/60 dark:hover:bg-white/[0.06]"
      >
        {/* Live / summary line */}
        <span className="min-w-0 flex-1 truncate">
          {running && !awaitingUser ? (
            <span aria-live="polite" className="flex items-center gap-1.5 text-[12.5px] font-medium text-neutral-600 dark:text-neutral-300">
              <span className="typing-dot inline-block h-1.5 w-1.5 rounded-full bg-orange-400" />
              <span className="truncate">{live}</span>
            </span>
          ) : (
            <span className="text-[12.5px] font-medium text-neutral-600 dark:text-neutral-300">{summary}</span>
          )}
        </span>
        {!running && elapsed > 0 && (
          <span className="shrink-0 text-[11px] tabular-nums text-neutral-400">{elapsed}s</span>
        )}
        <span className="shrink-0 text-[11px] text-neutral-400">{open ? "▾" : "▸"}</span>
      </button>

      {open && (
        <div className="space-y-2 border-t border-black/[0.05] dark:border-white/10 px-4 pb-4 pt-3">
          {/* Checklist */}
          <div className="space-y-1.5 rounded-xl bg-white dark:bg-neutral-900 px-3 py-2.5 ring-1 ring-black/[0.06] dark:ring-white/10">
            <CheckRow state={activity.steps.length > 0 || activity.done ? "done" : "running"}>
              Analyzing your question
            </CheckRow>
            <CheckRow state="done">Loading context</CheckRow>
            {researchRan && (
              <CheckRow state={!running || !researchRunning ? "done" : "running"}>
                Searching knowledge base
              </CheckRow>
            )}
            {sources.map((src) => (
              <div key={src.url} className="flex items-start gap-2.5 text-[13px]">
                <span className="mt-0.5 shrink-0 text-[11px] text-emerald-500">✓</span>
                <div className="min-w-0 flex-1 truncate text-neutral-600 dark:text-neutral-300">
                  Searched{" "}
                  <a
                    href={src.url}
                    target="_blank"
                    rel="noreferrer"
                    title={src.url}
                    className="text-neutral-800 dark:text-neutral-100 underline decoration-neutral-300 underline-offset-2 hover:decoration-orange-400 hover:text-orange-600 transition"
                  >
                    {domainOf(src.url)}
                  </a>
                </div>
              </div>
            ))}
            {extraSources > 0 && (
              <div className="flex items-start gap-2.5 text-[13px]">
                <span className="mt-0.5 shrink-0 text-[11px] text-emerald-500">✓</span>
                <div className="min-w-0 flex-1 truncate text-neutral-500 dark:text-neutral-400">
                  +{extraSources} more source{extraSources === 1 ? "" : "s"} in answer below
                </div>
              </div>
            )}
            <CheckRow state={activity.done ? "done" : "running"}>Writing the response</CheckRow>
          </div>

          {/* Step timeline (tool calls, reasoning, approvals) */}
          {children && (
            <div className="space-y-1.5 border-l-2 border-orange-200/60 dark:border-orange-500/30 pl-3 pt-1">
              {children}
            </div>
          )}
        </div>
      )}
    </div>
  );
});
