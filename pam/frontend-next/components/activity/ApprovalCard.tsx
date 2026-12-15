"use client";

import React, { useContext, useState } from "react";
import { AppCtx } from "../chat/ChatContext";
import type { Step } from "@/lib/types";
import { toolIcon } from "@/lib/tool-meta";
import { AlertTriangle } from "lucide-react";

function argsToText(args: unknown): string {
  try { return JSON.stringify(args ?? {}, null, 2); }
  catch { return "{}"; }
}

function argsFromText(t: string): unknown {
  try { return JSON.parse(t); }
  catch { return null; }
}

function humanSummary(tool: string, args: unknown): string | null {
  if (!args || typeof args !== "object" || Array.isArray(args)) return null;
  const a = args as Record<string, unknown>;
  const s = (v: unknown) =>
    typeof v === "string" || typeof v === "number" ? String(v) : "";
  if (tool === "book_hotel") {
    const bits = [
      s(a.area), s(a.check_in),
      a.nights ? `${s(a.nights)} nights` : "",
      a.guests ? `${s(a.guests)} guests` : "",
    ].filter(Boolean);
    return bits.length ? `Hotel · ${bits.join(" · ")}` : null;
  }
  if (tool === "book_cab") {
    const route = [s(a.from_place || a.from), s(a.to_place || a.to)]
      .filter(Boolean)
      .join(" → ");
    return route ? `Cab · ${route}${s(a.when) ? ` · ${s(a.when)}` : ""}` : null;
  }
  if (tool === "email_itinerary" && s(a.to))
    return `Email itinerary to ${s(a.to)}`;
  if (tool === "set_reminder" && (s(a.text) || s(a.message)))
    return `Reminder · ${s(a.text || a.message)}${s(a.when) ? ` · ${s(a.when)}` : ""}`;
  return null;
}

export function ApprovalCard({
  step,
  pinned,
}: {
  step: Extract<Step, { kind: "approval" }>;
  pinned?: boolean;
}) {
  const { resume } = useContext(AppCtx);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(() => argsToText(step.args));
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"" | "approve" | "always" | "edit" | "reject">("");
  const [done, setDone] = useState<"" | "approved" | "edited" | "rejected">(
    step.status === "pending" ? "" : (step.status as "approved" | "edited" | "rejected")
  );

  const Icon = toolIcon(step.tool);
  const simulated = /book_(hotel|cab)/.test(step.tool);
  const summary = humanSummary(step.tool, step.args);

  const act = async (kind: "approve" | "always" | "edit" | "reject") => {
    if (busy || done) return;
    let decision: { type: string; edited_action?: unknown; message?: string; always?: boolean };
    if (kind === "edit") {
      const parsed = argsFromText(text);
      if (parsed === null || typeof parsed !== "object") {
        setReason("Args must stay valid JSON to edit & approve.");
        return;
      }
      decision = { type: "edit", edited_action: { name: step.tool, args: parsed } };
    } else if (kind === "reject") {
      decision = { type: "reject", message: reason || "" };
    } else if (kind === "always") {
      decision = { type: "approve", always: true };
    } else {
      decision = { type: "approve" };
    }
    setBusy(kind);
    try {
      await resume([{ ...decision, _for: step.interruptId }]);
      setDone(kind === "approve" || kind === "always" ? "approved" : kind === "edit" ? "edited" : "rejected");
    } finally {
      setBusy("");
    }
  };

  return (
    <div
      className={`overflow-hidden rounded-2xl border-2 shadow-sm transition-all ${
        done
          ? "border-emerald-200 dark:border-emerald-500/30 bg-gradient-to-br from-emerald-50 dark:from-emerald-500/10 to-white dark:to-transparent"
          : "border-amber-300 bg-gradient-to-br from-amber-50 dark:from-amber-500/10 to-white dark:to-transparent"
      }`}
    >
      {/* Top accent bar */}
      {!done && (
        <div className="h-1 w-full bg-gradient-to-r from-amber-400 via-orange-400 to-amber-400" />
      )}
      {done && (
        <div className="h-1 w-full bg-gradient-to-r from-emerald-400 to-teal-400" />
      )}

      <div className="p-4">
        {/* Header row */}
        <div className="flex items-center gap-2.5">
          <span
            className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${
              done ? "bg-emerald-100 dark:bg-emerald-500/20 text-emerald-600" : "bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-300"
            }`}
          >
            <Icon className="h-4 w-4" />
          </span>
          <div className="flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-[13px] font-semibold text-neutral-800 dark:text-neutral-100">
                {done === "approved" && "✓ Approved"}
                {done === "edited" && "✓ Approved with edits"}
                {done === "rejected" && "✕ Rejected"}
                {!done && (
                  <span className="flex items-center gap-1">
                    <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
                    Needs your approval
                  </span>
                )}
              </span>
              {simulated && (
                <span className="rounded-full bg-neutral-900 px-2 py-0.5 text-[10px] font-bold text-white tracking-wide">
                  SIMULATED
                </span>
              )}
              {pinned && !done && (
                <span className="ml-auto rounded-full bg-amber-100 dark:bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold text-amber-700 dark:text-amber-300">
                  pinned
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Description */}
        <p className="mt-2.5 text-[13px] leading-relaxed text-neutral-700 dark:text-neutral-200">
          {step.description || `Run ${step.tool}?`}
        </p>

        {/* Summary pill */}
        {summary && (
          <div className="mt-2 inline-flex items-center gap-1.5 rounded-full bg-white dark:bg-neutral-900 px-3 py-1.5 text-[12px] font-medium text-neutral-700 dark:text-neutral-200 ring-1 ring-black/[0.08] dark:ring-white/10 shadow-sm">
            {summary}
          </div>
        )}

        {/* Actions */}
        {!done && (
          <div className="mt-3 space-y-2.5">
            {/* Edit toggle */}
            {!editing ? (
              <button
                onClick={() => setEditing(true)}
                className="text-[11px] font-medium text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-100 transition"
              >
                Advanced: view / edit details ▸
              </button>
            ) : (
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={5}
                spellCheck={false}
                className="w-full rounded-xl border border-neutral-200 dark:border-white/10 bg-white dark:bg-neutral-900 p-2.5 font-mono text-[11px] text-neutral-800 dark:text-neutral-100 outline-none focus:border-orange-300 transition"
              />
            )}

            {/* Reject reason */}
            <input
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Reject reason (optional)…"
              disabled={busy !== ""}
              className="w-full rounded-xl border border-neutral-200 dark:border-white/10 bg-white dark:bg-neutral-900 px-3 py-2 text-[12px] outline-none placeholder:text-neutral-400 focus:border-amber-300 transition disabled:opacity-50"
            />

            {/* Action buttons */}
            <div className="flex flex-wrap gap-2">
              <button
                disabled={busy !== ""}
                onClick={() => act("approve")}
                className="rounded-full bg-neutral-900 px-5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-neutral-700 active:scale-95 disabled:opacity-50"
              >
                {busy === "approve" ? "…" : "Approve"}
              </button>
              <button
                disabled={busy !== ""}
                onClick={() => act("always")}
                title={`Approve, and don't ask again before ${step.tool} (undo with /permissions reset)`}
                className="rounded-full border border-neutral-300 dark:border-white/15 bg-white dark:bg-neutral-900 px-4 py-2 text-xs font-semibold text-neutral-700 dark:text-neutral-200 shadow-sm transition hover:border-neutral-500 active:scale-95 disabled:opacity-50"
              >
                {busy === "always" ? "…" : "Always allow"}
              </button>
              <button
                disabled={busy !== ""}
                onClick={() => act("edit")}
                className="rounded-full border border-neutral-300 dark:border-white/15 bg-white dark:bg-neutral-900 px-5 py-2 text-xs font-semibold text-neutral-700 dark:text-neutral-200 shadow-sm transition hover:border-neutral-500 active:scale-95 disabled:opacity-50"
              >
                {busy === "edit" ? "…" : "Edit & approve"}
              </button>
              <button
                disabled={busy !== ""}
                onClick={() => act("reject")}
                className="rounded-full border border-red-200 dark:border-red-500/30 bg-white dark:bg-neutral-900 px-5 py-2 text-xs font-semibold text-red-600 dark:text-red-400 shadow-sm transition hover:bg-red-50 dark:hover:bg-red-500/10 hover:border-red-300 active:scale-95 disabled:opacity-50"
              >
                {busy === "reject" ? "…" : "Reject"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
