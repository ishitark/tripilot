"use client";

import React, { memo, useState } from "react";
import { Check, Copy, ChevronDown, ChevronRight, Zap, Bot, Brain, AlertTriangle } from "lucide-react";
import type { Step } from "@/lib/types";
import { toolIcon, toolLabel, THINKING_ICON, ERROR_ICON } from "@/lib/tool-meta";
import { ApprovalCard } from "./ApprovalCard";

function favicon(url: string): string {
  try {
    return `https://www.google.com/s2/favicons?domain=${new URL(url).hostname}&sz=32`;
  } catch {
    return "";
  }
}

function useCopied(): [boolean, (t: string) => void] {
  const [ok, setOk] = useState(false);
  return [
    ok,
    async (t: string) => {
      try {
        await navigator.clipboard.writeText(t);
        setOk(true);
        setTimeout(() => setOk(false), 1500);
      } catch { /* clipboard blocked */ }
    },
  ];
}

/* ─── Status badge ───────────────────────────────────────────── */
function StatusDot({ status }: { status: string }) {
  if (status === "done")
    return <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-emerald-100 dark:bg-emerald-500/20 text-[9px] text-emerald-600">✓</span>;
  if (status === "error")
    return <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-red-100 dark:bg-red-500/20 text-[9px] text-red-500">✕</span>;
  return (
    <span className="flex h-4 w-4 shrink-0 items-center justify-center">
      <span className="typing-dot inline-block h-1.5 w-1.5 rounded-full bg-orange-400" />
    </span>
  );
}

/* ─── Pretty value display ───────────────────────────────────── */
function PrettyValue({ value, label }: { value: unknown; label: string }) {
  const [more, setMore] = useState(false);
  const [copied, copy] = useCopied();
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  const lines = text.split("\n");
  const shown = more ? text : lines.slice(0, 10).join("\n");

  return (
    <div className="rounded-xl border border-black/[0.07] dark:border-white/10 bg-neutral-50 dark:bg-white/[0.04] overflow-hidden">
      <div className="flex items-center justify-between border-b border-black/[0.05] dark:border-white/10 px-2.5 py-1.5">
        <span className="text-[10px] font-bold uppercase tracking-wider text-neutral-400">{label}</span>
        <button
          onClick={() => copy(text)}
          className="rounded p-0.5 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-100 transition"
          title="Copy"
        >
          {copied ? <Check className="h-3 w-3 text-emerald-500" /> : <Copy className="h-3 w-3" />}
        </button>
      </div>
      <pre className="max-h-52 overflow-auto whitespace-pre-wrap px-2.5 py-2 font-mono text-[11px] leading-relaxed text-neutral-700 dark:text-neutral-200">
        {shown}
      </pre>
      {lines.length > 10 && (
        <button
          onClick={() => setMore(!more)}
          className="w-full border-t border-black/[0.05] dark:border-white/10 px-2.5 py-1 text-center text-[11px] font-medium text-neutral-500 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-white/10 hover:text-neutral-700 dark:hover:text-neutral-100 transition"
        >
          {more ? "Show less ▲" : `Show ${lines.length - 10} more lines ▼`}
        </button>
      )}
    </div>
  );
}

/* ─── Args table ─────────────────────────────────────────────── */
function fmtArgs(args: unknown): [string, string][] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return [];
  return Object.entries(args as Record<string, unknown>)
    .slice(0, 8)
    .map(([k, v]) => [
      k,
      typeof v === "string"
        ? v.length > 140 ? v.slice(0, 140) + "…" : v
        : JSON.stringify(v)?.slice(0, 140) ?? "",
    ]);
}

/* ─── Main TimelineStep ──────────────────────────────────────── */
export const TimelineStep = memo(function TimelineStep({
  step,
  depth = 0,
  elapsedMs,
}: {
  step: Step;
  depth?: number;
  /** Live wall-clock time from assistant-ui (useToolCallElapsed) while running. */
  elapsedMs?: number;
}) {
  const [open, setOpen] = useState(false);

  /* ── Thinking ── */
  if (step.kind === "thinking") {
    return (
      <div className="rounded-xl border border-black/[0.06] dark:border-white/10 bg-white dark:bg-neutral-900">
        <button
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex w-full items-center gap-2.5 px-3 py-2 text-left"
        >
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-lg bg-violet-100 dark:bg-violet-500/20">
            <Brain className="h-3 w-3 text-violet-500" />
          </span>
          <span className="flex-1 text-[12px] font-medium italic text-neutral-500 dark:text-neutral-400">
            {step.status === "running"
              ? "Thinking…"
              : `Thought · ${Math.max(1, Math.round(step.text.length / 400))}s`}
          </span>
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-neutral-400" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-neutral-400" />
          )}
        </button>
        {open && (
          <div className="border-t border-black/[0.05] dark:border-white/10 px-3 py-2.5 text-[12px] italic leading-relaxed text-neutral-500 dark:text-neutral-400 whitespace-pre-wrap">
            {step.text || "…"}
          </div>
        )}
      </div>
    );
  }

  /* ── Plan ── */
  if (step.kind === "plan") {
    const done = step.todos.filter((t) => /complet|done/i.test(t.status)).length;
    const pct = step.todos.length > 0 ? Math.round((done / step.todos.length) * 100) : 0;
    return (
      <div className="rounded-xl border border-black/[0.06] dark:border-white/10 bg-white dark:bg-neutral-900">
        <button
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex w-full items-center gap-2.5 px-3 py-2 text-left"
        >
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-lg bg-blue-100 dark:bg-blue-500/20">
            <Zap className="h-3 w-3 text-blue-500" />
          </span>
          <span className="flex-1 text-[12px] font-medium text-neutral-700 dark:text-neutral-200">
            Plan · {done}/{step.todos.length} done
          </span>
          {/* Mini progress bar */}
          <div className="h-1 w-16 overflow-hidden rounded-full bg-neutral-100 dark:bg-white/10">
            <div
              className="h-full rounded-full bg-blue-400 transition-all"
              style={{ width: `${pct}%` }}
            />
          </div>
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-neutral-400" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-neutral-400" />
          )}
        </button>
        {open && (
          <div className="space-y-1 border-t border-black/[0.05] dark:border-white/10 px-3 py-2.5">
            {step.todos.map((t, i) => {
              const isDone = /complet|done/i.test(t.status);
              const isRunning = /progress|running/i.test(t.status);
              return (
                <div key={i} className="flex items-start gap-2 text-[12px]">
                  <span className={`mt-0.5 shrink-0 text-[11px] ${isDone ? "text-emerald-500" : isRunning ? "text-orange-400" : "text-neutral-300"}`}>
                    {isDone ? "✓" : isRunning ? "◉" : "○"}
                  </span>
                  <span className={isDone ? "text-neutral-400 line-through" : "text-neutral-600 dark:text-neutral-300"}>
                    {t.content}
                  </span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  /* ── Approval ── */
  if (step.kind === "approval") {
    return <ApprovalCard step={step} />;
  }

  /* ── Sub-agent ── */
  if (step.kind === "subagent") {
    return (
      <div className="rounded-xl border border-black/[0.06] dark:border-white/10 bg-white dark:bg-neutral-900">
        <button
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex w-full items-center gap-2.5 px-3 py-2 text-left"
        >
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-lg bg-indigo-100 dark:bg-indigo-500/20">
            <Bot className="h-3 w-3 text-indigo-500" />
          </span>
          <span className="flex-1 truncate text-[12px] font-semibold text-neutral-700 dark:text-neutral-200">
            {step.name}
          </span>
          {step.status === "running" ? (
            <span className="flex items-center gap-1 text-[11px] font-medium text-amber-500">
              <span className="typing-dot inline-block h-1.5 w-1.5 rounded-full bg-amber-400" />
              running
            </span>
          ) : (
            <span className="flex items-center gap-1 text-[11px] font-medium text-emerald-600">
              <span className="text-[9px]">✓</span> done
            </span>
          )}
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-neutral-400 ml-1" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-neutral-400 ml-1" />
          )}
        </button>
        {typeof step.task === "string" && step.task && (
          <div className="border-t border-black/[0.05] dark:border-white/10 px-3 py-1.5 text-[11px] text-neutral-400 truncate">
            {step.task}
          </div>
        )}
        {open && (
          <div className="space-y-1.5 border-t border-black/[0.05] dark:border-white/10 px-3 py-2.5">
            {step.children.length === 0 && (
              <div className="text-[11px] text-neutral-400 italic">delegating…</div>
            )}
            {step.children.map((c) => (
              <TimelineStep key={c.id} step={c} depth={depth + 1} />
            ))}
          </div>
        )}
      </div>
    );
  }

  /* ── Tool step ── */
  const Icon = toolIcon(step.tool);
  const label = toolLabel(step.tool, step.args);
  const entries = fmtArgs(step.args);

  const statusColor =
    step.status === "done"
      ? "bg-emerald-100 dark:bg-emerald-500/20"
      : step.status === "error"
      ? "bg-red-100 dark:bg-red-500/20"
      : "bg-orange-50 dark:bg-orange-500/10";

  return (
    <div className={`rounded-xl border border-black/[0.06] dark:border-white/10 bg-white dark:bg-neutral-900 overflow-hidden`}>
      <button
        aria-expanded={open}
        aria-controls={`tool-${step.id}`}
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2.5 px-3 py-2 text-left hover:bg-neutral-50/80 dark:hover:bg-white/[0.06] transition"
      >
        {/* Tool icon badge */}
        <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-lg ${statusColor}`}>
          {step.status === "error" ? (
            <AlertTriangle className="h-3 w-3 text-red-500" />
          ) : (
            <Icon className="h-3 w-3 text-neutral-600 dark:text-neutral-300" />
          )}
        </span>

        {/* Label */}
        <span className="min-w-0 flex-1 truncate text-[12px] font-medium text-neutral-700 dark:text-neutral-200">
          {label}
        </span>

        {/* Latency */}
        {step.status === "done" && step.latencyMs !== undefined && (
          <span className="shrink-0 rounded-full bg-neutral-100 dark:bg-white/10 px-1.5 py-0.5 text-[10px] tabular-nums text-neutral-400">
            {(step.latencyMs / 1000).toFixed(1)}s
          </span>
        )}

        {step.status === "running" && elapsedMs !== undefined && elapsedMs >= 1000 && (
          <span className="shrink-0 rounded-full bg-orange-50 px-1.5 py-0.5 text-[10px] tabular-nums text-orange-500 dark:bg-orange-500/10">
            {Math.floor(elapsedMs / 1000)}s
          </span>
        )}

        {/* Status */}
        <StatusDot status={step.status} />

        {open ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-neutral-400" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-neutral-400" />
        )}
      </button>

      {/* Error message */}
      {step.status === "error" && step.error && (
        <div className="border-t border-red-100 dark:border-red-500/20 bg-red-50 dark:bg-red-500/10 px-3 py-2 text-[12px] text-red-600 dark:text-red-400">
          {step.error.slice(0, 300)}
        </div>
      )}

      {/* Expanded content */}
      {open && (
        <div id={`tool-${step.id}`} className="space-y-2.5 border-t border-black/[0.05] dark:border-white/10 px-3 py-3">
          {/* Source chips */}
          {step.sources && step.sources.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {step.sources.map((s, i) => (
                <a
                  key={i}
                  href={s.url}
                  target="_blank"
                  rel="noreferrer"
                  title={s.url}
                  className="flex max-w-full items-center gap-1.5 rounded-full border border-black/[0.08] dark:border-white/10 bg-neutral-50 dark:bg-white/[0.04] px-2.5 py-1 text-[11px] text-neutral-600 dark:text-neutral-300 shadow-sm transition hover:border-orange-200 hover:text-orange-600"
                >
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={favicon(s.url)} alt="" className="h-3 w-3 shrink-0 rounded-sm" loading="lazy" />
                  <span className="truncate max-w-[160px]">{s.title || new URL(s.url).hostname}</span>
                </a>
              ))}
            </div>
          )}

          {/* Args table */}
          {entries.length > 0 && (
            <div className="rounded-xl border border-black/[0.07] dark:border-white/10 bg-neutral-50 dark:bg-white/[0.04] overflow-hidden">
              <div className="border-b border-black/[0.05] dark:border-white/10 px-2.5 py-1.5">
                <span className="text-[10px] font-bold uppercase tracking-wider text-neutral-400">Input</span>
              </div>
              <div className="divide-y divide-black/[0.04] dark:divide-white/[0.06]">
                {entries.map(([k, v]) => (
                  <div key={k} className="flex gap-0 text-[11px]">
                    <code className="w-24 shrink-0 border-r border-black/[0.05] dark:border-white/10 bg-neutral-100/60 dark:bg-white/[0.06] px-2 py-1.5 font-mono text-neutral-500 dark:text-neutral-400">
                      {k}
                    </code>
                    <span className="break-words px-2 py-1.5 text-neutral-600 dark:text-neutral-300 min-w-0 flex-1">
                      {v}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Output */}
          {step.result !== undefined && step.result !== null && step.result !== "" && (
            <PrettyValue value={step.result} label="Output" />
          )}
        </div>
      )}
    </div>
  );
});
