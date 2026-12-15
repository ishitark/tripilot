"use client";

import React from "react";
import { AlertTriangle } from "lucide-react";

/* Budget chart in plain HTML (no chart library): meter for spend vs limit,
   one stacked bar for the category split, and a legend that doubles as the
   table view. Colors are the validated --viz-* tokens in globals.css. */

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;

/* ─── Budget ──────────────────────────────────────────────────── */

// Color follows the category (entity), never its rank: known kinds keep a slot.
const CATEGORY_SLOT: [RegExp, number][] = [
  [/stay|hotel|accom|lodg|room/i, 1],
  [/food|dining|meal|eat|restaurant/i, 2],
  [/transport|travel|cab|taxi|car|bus|train|flight|fuel/i, 3],
  [/activit|sight|entry|ticket|tour|experience/i, 4],
  [/shop|souvenir|misc|buffer|extra|tip/i, 5],
];

function slotColors(names: string[]): Record<string, string> {
  const out: Record<string, string> = {};
  const used = new Set<number>();
  for (const n of names) {
    const hit = CATEGORY_SLOT.find(([re, slot]) => re.test(n) && !used.has(slot));
    if (hit) { out[n] = `var(--viz-${hit[1]})`; used.add(hit[1]); }
  }
  // Unknown categories take the next free slot in fixed order; past five → "other" gray.
  for (const n of names) {
    if (out[n]) continue;
    const free = [1, 2, 3, 4, 5].find((s) => !used.has(s));
    if (free) { out[n] = `var(--viz-${free})`; used.add(free); }
    else out[n] = "var(--viz-other)";
  }
  return out;
}

export function BudgetBreakdown({
  perCategory, total, budget,
}: {
  perCategory: Record<string, number>;
  total: number;
  budget: number;
}) {
  const cats = Object.entries(perCategory).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const colors = slotColors(cats.map(([k]) => k));
  const sum = cats.reduce((a, [, v]) => a + v, 0) || 1;
  const [hover, setHover] = React.useState<number | null>(null);
  const over = budget > 0 && total > budget;
  const usedPct = budget > 0 ? Math.round((total / budget) * 100) : 0;

  return (
    <div className="space-y-3">
      {/* Meter: spend against the limit (status color only when over) */}
      {budget > 0 && (
        <div>
          <div className="mb-1.5 flex items-baseline justify-between text-[12px]">
            <span className="text-neutral-600 dark:text-neutral-300">
              <b className="text-neutral-900 dark:text-neutral-50">{inr(total)}</b> of {inr(budget)}
            </span>
            <span className={`flex items-center gap-1 font-medium ${over ? "text-red-600 dark:text-red-400" : "text-neutral-500 dark:text-neutral-400"}`}>
              {over && <AlertTriangle className="h-3 w-3" />}
              {over ? `Over by ${inr(total - budget)}` : `${usedPct}% used · ${inr(budget - total)} left`}
            </span>
          </div>
          <div
            role="meter"
            aria-valuemin={0}
            aria-valuemax={budget}
            aria-valuenow={total}
            aria-label="Budget used"
            className="h-2 overflow-hidden rounded-[4px]"
            style={{ background: over ? "var(--viz-over-track)" : "var(--viz-track)" }}
          >
            <div className="h-full rounded-[4px]" style={{ width: `${Math.min(100, usedPct)}%`, background: over ? "var(--viz-over)" : "var(--viz-2)" }} />
          </div>
        </div>
      )}

      {/* Part-to-whole: one stacked bar, 2px surface gaps between segments */}
      {cats.length > 0 && (
        <div className="relative pt-5">
          {hover !== null && (
            <div className="pointer-events-none absolute left-0 top-0 text-[11px] text-neutral-600 dark:text-neutral-300">
              <b className="text-neutral-900 dark:text-neutral-50">{cats[hover][0]}</b> · {inr(cats[hover][1])} · {Math.round((cats[hover][1] / sum) * 100)}%
            </div>
          )}
          <div className="flex h-3 gap-[2px]" onMouseLeave={() => setHover(null)}>
            {cats.map(([k, v], i) => (
              <div
                key={k}
                onMouseEnter={() => setHover(i)}
                className={`h-full transition-opacity ${i === 0 ? "rounded-l-[4px]" : ""} ${i === cats.length - 1 ? "rounded-r-[4px]" : ""} ${hover !== null && hover !== i ? "opacity-40" : ""}`}
                style={{ width: `${(v / sum) * 100}%`, minWidth: 4, background: colors[k] }}
                title={`${k}: ${inr(v)} (${Math.round((v / sum) * 100)}%)`}
              />
            ))}
          </div>
        </div>
      )}

      {/* Legend that doubles as the table view (values always visible) */}
      <table className="w-full text-[12.5px]">
        <tbody>
          {cats.map(([k, v], i) => (
            <tr
              key={k}
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
              className={`transition ${hover === i ? "bg-neutral-50 dark:bg-white/[0.04]" : ""}`}
            >
              <td className="py-1 pr-2">
                <span className="flex items-center gap-2 capitalize text-neutral-700 dark:text-neutral-200">
                  <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: colors[k] }} />
                  {k}
                </span>
              </td>
              <td className="py-1 text-right font-semibold tabular-nums text-neutral-900 dark:text-neutral-50">{inr(v)}</td>
              <td className="w-12 py-1 text-right tabular-nums text-neutral-500 dark:text-neutral-400">{Math.round((v / sum) * 100)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

