"use client";

import React from "react";
import {
  Bar, BarChart, CartesianGrid, LabelList, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

/* Weather charts from real weather_forecast results (Recharts; loaded lazily).
   Colors are the validated data-viz tokens in globals.css (--viz-*), so light
   and dark each get their own stepped palette. Text never wears series color. */

/* ─── Weather (two charts on one x-axis — never a dual y-axis) ─── */

type Day = { date?: unknown; tmax?: unknown; tmin?: unknown; rain_pct?: unknown };

function shortDay(iso: string) {
  const d = new Date(`${iso}T00:00:00`);
  return isNaN(+d) ? iso : d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric" });
}

const axisTick = { fill: "var(--viz-text)", fontSize: 10.5 };

function ChartTip({ active, payload, label, unit }: {
  active?: boolean; payload?: { name: string; value: number; color: string }[]; label?: string; unit: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-black/10 bg-white px-2.5 py-1.5 text-[11px] shadow-lg dark:border-white/10 dark:bg-neutral-900">
      <div className="mb-0.5 font-semibold text-neutral-900 dark:text-neutral-50">{label}</div>
      {payload.map((p) => (
        <div key={p.name} className="flex items-center gap-1.5 text-neutral-600 dark:text-neutral-300">
          <span className="h-2 w-2 rounded-full" style={{ background: p.color }} />
          {p.name}: <b className="text-neutral-900 dark:text-neutral-50">{Math.round(p.value)}{unit}</b>
        </div>
      ))}
    </div>
  );
}

export function WeatherCharts({ days }: { days: Day[] }) {
  const data = days.slice(0, 8).map((d) => ({
    day: shortDay(String(d.date ?? "")),
    High: Number(d.tmax),
    Low: Number(d.tmin),
    Rain: Math.max(0, Math.min(100, Number(d.rain_pct) || 0)),
  })).filter((d) => !isNaN(d.High) && !isNaN(d.Low));
  if (data.length < 2) return null;

  // Clean ticks: step 5° (10° for wide ranges), padded one step either side.
  const minT = Math.min(...data.map((d) => d.Low));
  const maxT = Math.max(...data.map((d) => d.High));
  const step = maxT - minT > 20 ? 10 : 5;
  const lo = Math.floor(minT / step) * step - step;
  const hi = Math.ceil(maxT / step) * step + step;
  const ticks: number[] = [];
  for (let t = lo; t <= hi; t += step) ticks.push(t);
  const dot = (key: "High" | "Low") => ({ r: 4, strokeWidth: 2, stroke: "var(--viz-surface)", fill: key === "High" ? "var(--viz-2)" : "var(--viz-1)" });
  const last = data.length - 1;
  // Direct label on the last point only (the endpoint), never on every point.
  const endLabel = (key: "High" | "Low") => (props: { index?: number; x?: string | number; y?: string | number; value?: unknown }) =>
    props.index === last && props.x !== undefined && props.y !== undefined ? (
      <text x={Number(props.x) + 8} y={Number(props.y) + 4} fontSize={11} fontWeight={600} fill="var(--viz-text)">
        {Math.round(Number(props.value))}° {key === "High" ? "high" : "low"}
      </text>
    ) : null;

  return (
    <div className="rounded-2xl border border-black/[0.07] bg-white p-4 shadow-sm dark:border-white/10 dark:bg-neutral-900">
      <div className="mb-1 flex items-center justify-between">
        <span className="text-[12.5px] font-semibold text-neutral-900 dark:text-neutral-50">Temperature</span>
        {/* Legend (2 series): mark beside text, text in ink */}
        <span className="flex items-center gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
          <span className="flex items-center gap-1"><span className="h-0.5 w-3 rounded" style={{ background: "var(--viz-2)" }} />High</span>
          <span className="flex items-center gap-1"><span className="h-0.5 w-3 rounded" style={{ background: "var(--viz-1)" }} />Low</span>
        </span>
      </div>
      <div className="h-36">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 8, right: 56, bottom: 0, left: -18 }}>
            <CartesianGrid vertical={false} stroke="var(--viz-grid)" />
            <XAxis dataKey="day" tick={false} axisLine={false} tickLine={false} height={4} />
            <YAxis domain={[lo, hi]} ticks={ticks} tick={axisTick} axisLine={false} tickLine={false} tickFormatter={(v) => `${v}°`} width={44} allowDecimals={false} />
            <Tooltip content={<ChartTip unit="°C" />} cursor={{ stroke: "var(--viz-grid)", strokeWidth: 1 }} />
            <Line type="monotone" dataKey="High" stroke="var(--viz-2)" strokeWidth={2} strokeLinecap="round" dot={dot("High")} activeDot={{ ...dot("High"), r: 5 }} isAnimationActive={false}>
              <LabelList content={endLabel("High")} />
            </Line>
            <Line type="monotone" dataKey="Low" stroke="var(--viz-1)" strokeWidth={2} strokeLinecap="round" dot={dot("Low")} activeDot={{ ...dot("Low"), r: 5 }} isAnimationActive={false}>
              <LabelList content={endLabel("Low")} />
            </Line>
          </LineChart>
        </ResponsiveContainer>
      </div>

      <div className="mb-1 mt-3 text-[12.5px] font-semibold text-neutral-900 dark:text-neutral-50">Chance of rain</div>
      <div className="h-24">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 14, right: 56, bottom: 0, left: -18 }}>
            <CartesianGrid vertical={false} stroke="var(--viz-grid)" />
            <XAxis dataKey="day" tick={axisTick} axisLine={false} tickLine={false} interval={0} />
            <YAxis domain={[0, 100]} ticks={[0, 50, 100]} tick={axisTick} axisLine={false} tickLine={false} tickFormatter={(v) => `${v}%`} width={44} />
            <Tooltip content={<ChartTip unit="%" />} cursor={{ fill: "var(--viz-grid)", opacity: 0.5 }} />
            <Bar dataKey="Rain" fill="var(--viz-3)" maxBarSize={24} radius={[4, 4, 0, 0]} isAnimationActive={false}>
              <LabelList dataKey="Rain" position="top" fontSize={10.5} fill="var(--viz-text)" formatter={(v: unknown) => `${Math.round(Number(v))}%`} />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
