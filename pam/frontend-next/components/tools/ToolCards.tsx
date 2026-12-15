"use client";

import React from "react";
import type { DataMessagePartComponent } from "@assistant-ui/react";
import {
  CalendarDays, Car, CheckCircle2, Download, FileText, Hotel, Luggage, MapPin, Navigation,
  ShieldAlert, ThermometerSun, Umbrella, Wallet,
} from "lucide-react";
import { apiUrl } from "@/lib/api";
import { BudgetBreakdown } from "./BudgetChart";

/* Result cards under the answer, one per tool, built from the tool's real JSON
   (lib/parts.ts turns finished tool calls into `data-<tool>` message parts). */

type Obj = Record<string, unknown>;
const num = (v: unknown) => (typeof v === "number" ? v : Number(v));
const str = (v: unknown) => (v === undefined || v === null ? "" : String(v));
const inr = (v: unknown) => `₹${Math.round(num(v) || 0).toLocaleString("en-IN")}`;

/* ─── Shared shell ────────────────────────────────────────────── */
function Card({
  icon: Icon, title, sub, tone = "neutral", badge, children,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: React.ReactNode;
  sub?: React.ReactNode;
  tone?: "neutral" | "sky" | "orange" | "emerald" | "violet";
  badge?: React.ReactNode;
  children?: React.ReactNode;
}) {
  const tones = {
    neutral: "bg-neutral-100 text-neutral-600 dark:bg-white/10 dark:text-neutral-300",
    sky: "bg-sky-100 text-sky-600 dark:bg-sky-500/15 dark:text-sky-300",
    orange: "bg-orange-100 text-orange-600 dark:bg-orange-500/15 dark:text-orange-300",
    emerald: "bg-emerald-100 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300",
    violet: "bg-violet-100 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300",
  };
  return (
    <div className="animate-fade-up overflow-hidden rounded-2xl border border-black/[0.07] bg-white shadow-sm dark:border-white/10 dark:bg-neutral-900">
      <div className="flex items-center gap-2.5 px-4 pt-3.5">
        <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-xl ${tones[tone]}`}>
          <Icon className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-[13px] font-semibold text-neutral-900 dark:text-neutral-50">{title}</div>
          {sub && <div className="truncate text-[11px] text-neutral-500 dark:text-neutral-400">{sub}</div>}
        </div>
        {badge}
      </div>
      <div className="px-4 pb-4 pt-3">{children}</div>
    </div>
  );
}

function Simulated() {
  return (
    <span className="shrink-0 rounded-full bg-neutral-900 px-2 py-0.5 text-[9.5px] font-bold tracking-wide text-white dark:bg-white dark:text-neutral-900">
      SIMULATED
    </span>
  );
}

/* ─── Weather ─────────────────────────────────────────────────── */
// WMO weather interpretation codes (Open-Meteo).
function wmo(code: number): [string, string] {
  if (code === 0) return ["☀️", "Clear"];
  if (code <= 2) return ["🌤️", "Partly cloudy"];
  if (code === 3) return ["☁️", "Overcast"];
  if (code <= 48) return ["🌫️", "Fog"];
  if (code <= 57) return ["🌦️", "Drizzle"];
  if (code <= 67) return ["🌧️", "Rain"];
  if (code <= 77) return ["🌨️", "Snow"];
  if (code <= 82) return ["🌧️", "Showers"];
  if (code <= 86) return ["🌨️", "Snow showers"];
  return ["⛈️", "Thunderstorm"];
}

function dayLabel(iso: string) {
  const d = new Date(`${iso}T00:00:00`);
  return isNaN(+d) ? iso : d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

const WeatherCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const days = (Array.isArray(data.days) ? data.days : []) as Obj[];
  if (!days.length) return null;
  return (
    <Card icon={ThermometerSun} tone="sky" title={`Weather · ${str(data.city)}`} sub="Daily forecast · open-meteo.com">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {days.slice(0, 8).map((d) => {
          const [emoji, label] = wmo(num(d.code));
          const rain = Math.max(0, Math.min(100, num(d.rain_pct) || 0));
          return (
            <div key={str(d.date)} className="rounded-xl bg-gradient-to-b from-sky-50 to-white p-2.5 ring-1 ring-sky-100 dark:from-sky-500/10 dark:to-transparent dark:ring-sky-500/20">
              <div className="text-[10.5px] font-semibold text-sky-600 dark:text-sky-300">{dayLabel(str(d.date))}</div>
              <div className="mt-1 flex items-center gap-1.5">
                <span className="text-lg leading-none" title={label}>{emoji}</span>
                <span className="text-[15px] font-bold text-neutral-900 dark:text-neutral-50">{Math.round(num(d.tmax))}°</span>
                <span className="text-[12px] text-neutral-400">{Math.round(num(d.tmin))}°</span>
              </div>
              <div className="mt-1.5 flex items-center gap-1 text-[10.5px] text-neutral-500 dark:text-neutral-400">
                <Umbrella className="h-3 w-3" /> {rain}%
              </div>
              <div className="mt-1 h-1 overflow-hidden rounded-full bg-sky-100 dark:bg-sky-500/20">
                <div className="h-full rounded-full bg-sky-400" style={{ width: `${rain}%` }} />
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
};

const ClimateCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const month = new Date(2000, Math.max(0, num(data.month) - 1), 1).toLocaleString("en-IN", { month: "long" });
  return (
    <Card icon={ThermometerSun} tone="sky" title={`Typical ${month} · ${str(data.city)}`} sub={str(data.basis) || "Climate averages"}>
      <div className="flex flex-wrap gap-6 text-[13px]">
        <div><div className="text-[11px] text-neutral-500 dark:text-neutral-400">Avg high</div><div className="text-lg font-bold text-neutral-900 dark:text-neutral-50">{Math.round(num(data.avg_high))}°C</div></div>
        <div><div className="text-[11px] text-neutral-500 dark:text-neutral-400">Avg low</div><div className="text-lg font-bold text-neutral-900 dark:text-neutral-50">{Math.round(num(data.avg_low))}°C</div></div>
        <div><div className="text-[11px] text-neutral-500 dark:text-neutral-400">Rainy days</div><div className="text-lg font-bold text-neutral-900 dark:text-neutral-50">{str(data.rainy_days)}</div></div>
      </div>
    </Card>
  );
};

/* ─── Budget ──────────────────────────────────────────────────── */
const BudgetCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const total = num(data.grand_total) || 0;
  const budget = num(data.budget) || 0;
  const within = !(budget > 0 && total > budget);
  return (
    <Card
      icon={Wallet}
      tone={within ? "emerald" : "orange"}
      title={`Budget · ${inr(total)}${budget ? ` of ${inr(budget)}` : ""}`}
      sub="Estimated costs by category"
      badge={budget > 0 && (
        <span className={`shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${within ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300" : "bg-red-50 text-red-600 dark:bg-red-500/10 dark:text-red-400"}`}>
          {within ? "✓ Within budget" : "⚠ Over budget"}
        </span>
      )}
    >
      <BudgetBreakdown perCategory={(data.per_category ?? {}) as Record<string, number>} total={total} budget={budget} />
      <p className="mt-3 text-[10.5px] text-neutral-400">Estimates — keep a 10–15% buffer.</p>
    </Card>
  );
};

/* ─── Places & routes ─────────────────────────────────────────── */
const PlacesCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const places = (Array.isArray(data.places) ? data.places : []) as Obj[];
  if (!places.length) return null;
  const kind = str(data.kind);
  return (
    <Card icon={MapPin} tone="orange" title={`${kind ? kind[0].toUpperCase() + kind.slice(1) + "s" : "Places"} near ${str(data.city)}`} sub="OpenStreetMap">
      <ol className="grid gap-1.5 sm:grid-cols-2">
        {places.slice(0, 8).map((p, i) => (
          <li key={`${str(p.name)}-${i}`}>
            <a
              href={str(p.url)}
              target="_blank"
              rel="noreferrer"
              className="group flex items-center gap-2 rounded-xl px-2 py-1.5 text-[12.5px] text-neutral-700 transition hover:bg-orange-50 hover:text-orange-700 dark:text-neutral-200 dark:hover:bg-orange-500/10 dark:hover:text-orange-300"
            >
              <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-orange-100 text-[10px] font-bold text-orange-600 dark:bg-orange-500/20 dark:text-orange-300">{i + 1}</span>
              <span className="truncate">{str(p.name)}</span>
              <Navigation className="ml-auto h-3 w-3 shrink-0 opacity-0 transition group-hover:opacity-100" />
            </a>
          </li>
        ))}
      </ol>
    </Card>
  );
};

const RouteCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const mins = num(data.minutes) || 0;
  const h = Math.floor(mins / 60);
  const dur = h ? `${h} h ${mins % 60} min` : `${mins} min`;
  const maps = `https://www.google.com/maps/dir/?api=1&origin=${encodeURIComponent(str(data.from))}&destination=${encodeURIComponent(str(data.to))}`;
  return (
    <Card icon={Car} tone="violet" title={`${str(data.from)} → ${str(data.to)}`} sub="Driving · OSRM">
      <div className="flex items-end justify-between gap-4">
        <div className="flex gap-6">
          <div><div className="text-[11px] text-neutral-500 dark:text-neutral-400">Distance</div><div className="text-lg font-bold text-neutral-900 dark:text-neutral-50">{str(data.km)} km</div></div>
          <div><div className="text-[11px] text-neutral-500 dark:text-neutral-400">Drive time</div><div className="text-lg font-bold text-neutral-900 dark:text-neutral-50">{dur}</div></div>
        </div>
        <a href={maps} target="_blank" rel="noreferrer" className="rounded-full border border-black/10 px-3 py-1.5 text-[11.5px] font-medium text-neutral-600 transition hover:border-violet-300 hover:text-violet-600 dark:border-white/10 dark:text-neutral-300">
          Open in Maps ↗
        </a>
      </div>
    </Card>
  );
};

/* ─── Bookings (sandbox) ──────────────────────────────────────── */
const HotelCard: DataMessagePartComponent<Obj> = ({ data }) => (
  <Card icon={Hotel} tone="emerald" title={`Hotel · ${str(data.area)}`} sub={`Confirmation ${str(data.id)}`} badge={<Simulated />}>
    <div className="grid grid-cols-3 gap-3 rounded-xl border border-dashed border-emerald-300 bg-emerald-50/50 p-3 text-[12px] dark:border-emerald-500/30 dark:bg-emerald-500/5">
      <div><div className="text-[10.5px] text-neutral-500 dark:text-neutral-400">Check-in</div><div className="font-semibold text-neutral-900 dark:text-neutral-50">{str(data.check_in)}</div></div>
      <div><div className="text-[10.5px] text-neutral-500 dark:text-neutral-400">Nights</div><div className="font-semibold text-neutral-900 dark:text-neutral-50">{str(data.nights)}</div></div>
      <div><div className="text-[10.5px] text-neutral-500 dark:text-neutral-400">Guests</div><div className="font-semibold text-neutral-900 dark:text-neutral-50">{str(data.guests)}</div></div>
    </div>
    <p className="mt-2 text-[10.5px] text-neutral-400">{str(data.status)}</p>
  </Card>
);

const CabCard: DataMessagePartComponent<Obj> = ({ data }) => (
  <Card icon={Car} tone="emerald" title={`Cab · ${str(data.from)} → ${str(data.to)}`} sub={`Confirmation ${str(data.id)} · ${str(data.at)}`} badge={<Simulated />}>
    <p className="text-[10.5px] text-neutral-400">{str(data.status)}</p>
  </Card>
);

/* ─── Trip artifacts ──────────────────────────────────────────── */
const PackingCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const items = str(data.packing).split("\n").map((l) => l.replace(/^- \[[ x]\]\s*/, "").trim()).filter(Boolean);
  const [done, setDone] = React.useState<Set<number>>(new Set());
  return (
    <Card icon={Luggage} tone="violet" title="Packing list" sub={`${done.size}/${items.length} packed · weather-aware`}>
      <div className="grid gap-1 sm:grid-cols-2">
        {items.map((it, i) => (
          <label key={i} className="flex cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 text-[12.5px] text-neutral-700 hover:bg-neutral-50 dark:text-neutral-200 dark:hover:bg-white/[0.04]">
            <input
              type="checkbox"
              checked={done.has(i)}
              onChange={() => setDone((s) => { const n = new Set(s); n.has(i) ? n.delete(i) : n.add(i); return n; })}
              className="h-3.5 w-3.5 accent-orange-500"
            />
            <span className={done.has(i) ? "text-neutral-400 line-through" : ""}>{it}</span>
          </label>
        ))}
      </div>
    </Card>
  );
};

const ExportCard: DataMessagePartComponent<Obj> = ({ data }) => {
  const fmt = str(data.format).toLowerCase();
  const Icon = fmt === "ics" ? CalendarDays : FileText;
  const label = fmt === "ics" ? "Calendar file" : fmt === "md" ? "Markdown itinerary" : "PDF itinerary";
  return (
    <Card icon={Icon} tone="orange" title={label} sub={str(data.name)}>
      <a
        href={apiUrl(str(data.url))}
        download
        className="inline-flex items-center gap-1.5 rounded-full bg-neutral-900 px-4 py-2 text-[12px] font-semibold text-white shadow-sm transition hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
      >
        <Download className="h-3.5 w-3.5" /> Download .{fmt || "pdf"}
      </a>
    </Card>
  );
};

const SavedCard: DataMessagePartComponent<Obj> = ({ data }) => (
  <div className="inline-flex items-center gap-2 rounded-full bg-emerald-50 px-3.5 py-1.5 text-[12px] font-medium text-emerald-700 ring-1 ring-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/30">
    <CheckCircle2 className="h-3.5 w-3.5" /> Saved: {str(data.title)} <code className="opacity-60">{str(data.trip_id)}</code>
  </div>
);

/** Guardrail / budget notice from the backend (`guardrail` / `notice` SSE events). */
const NoticeCard: DataMessagePartComponent<Obj> = ({ data }) => (
  <div role="status" className="flex items-start gap-2 rounded-xl bg-amber-50 px-3.5 py-2.5 text-[12.5px] leading-relaxed text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-200 dark:ring-amber-500/30">
    <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" /> <span>{str(data.message)}</span>
  </div>
);

/** `MessagePrimitive.Parts components.data.by_name` — keyed by tool name. */
export const toolCards: Record<string, DataMessagePartComponent<Obj>> = {
  weather_forecast: WeatherCard,
  climate_typical: ClimateCard,
  budget_calc: BudgetCard,
  nearby_places: PlacesCard,
  travel_distance: RouteCard,
  book_hotel: HotelCard,
  book_cab: CabCard,
  create_packing_list: PackingCard,
  export_itinerary: ExportCard,
  create_calendar_file: ExportCard,
  save_trip: SavedCard,
  notice: NoticeCard,
};
