"use client";

import React from "react";
import type { DataMessagePartComponent } from "@assistant-ui/react";
import { CalendarDays, CloudSun, Download, Map as MapIcon, Save, Wallet, X } from "lucide-react";
import { apiUrl } from "@/lib/api";
import { buildCanvas, type CanvasCard, type CanvasTab } from "@/lib/canvas";
import { useApp } from "../chat/ChatContext";
import { Markdown } from "../chat/markdown";
import { PlaceIndexContext } from "../chat/PlaceViews";
import { buildPlaceIndex } from "@/lib/places";
import { toolCards } from "../tools/ToolCards";
import dynamic from "next/dynamic";

// Recharts only loads when the Weather tab is opened.
const WeatherCharts = dynamic(() => import("../tools/WeatherChart").then((m) => m.WeatherCharts), {
  ssr: false,
  loading: () => <div className="skeleton h-64 rounded-2xl" />,
});

/* Trip Canvas — the plan from one answer, laid out in tabs beside the chat
   (bottom sheet on small screens), like a Claude artifact. */

const TAB_META: Record<CanvasTab, { label: string; icon: React.ComponentType<{ className?: string }> }> = {
  itinerary: { label: "Itinerary", icon: CalendarDays },
  weather: { label: "Weather", icon: CloudSun },
  budget: { label: "Budget", icon: Wallet },
  map: { label: "Map", icon: MapIcon },
};

/** Render a tool card outside a message (the card only reads `data`). */
function Card({ card }: { card: CanvasCard }) {
  const C = toolCards[card.tool] as DataMessagePartComponent<Record<string, unknown>> | undefined;
  if (!C) return null;
  const props = { type: "data", name: card.tool, data: card.data, status: { type: "complete" } };
  return <C {...(props as unknown as React.ComponentProps<typeof C>)} />;
}

function Itinerary({ model }: { model: NonNullable<ReturnType<typeof buildCanvas>> }) {
  const { intro, days, outro } = model.itinerary;
  const [showNotes, setShowNotes] = React.useState(false);
  // The intro often repeats the title heading; drop a leading heading line.
  const lead = intro.replace(/^#{1,3}\s+.*\n?/, "").trim();
  return (
    <div className="space-y-4">
      {lead && <Markdown text={lead} className="text-[13px] text-neutral-600 dark:text-neutral-300" />}
      <ol className="relative space-y-3 before:absolute before:bottom-4 before:left-[15px] before:top-4 before:w-px before:bg-orange-200 dark:before:bg-orange-500/30">
        {days.map((d) => (
          <li key={d.n} className="relative pl-11">
            <span className="absolute left-0 top-3 flex h-8 w-8 items-center justify-center rounded-full bg-orange-500 text-[12px] font-bold text-white shadow-md shadow-orange-500/30 ring-4 ring-white dark:ring-neutral-950">
              {d.n}
            </span>
            <div className="rounded-2xl border border-black/[0.07] bg-white p-4 shadow-sm dark:border-white/10 dark:bg-neutral-900">
              <div className="mb-2 flex items-baseline gap-2">
                <span className="text-[10.5px] font-bold uppercase tracking-wider text-orange-500">Day {d.n}</span>
                {d.title && <span className="truncate font-display text-[14.5px] font-semibold text-neutral-900 dark:text-neutral-50">{d.title}</span>}
              </div>
              {d.body ? <Markdown text={d.body} className="text-[13.5px]" /> : <p className="text-[12px] text-neutral-400">No details.</p>}
            </div>
          </li>
        ))}
      </ol>
      {outro && (
        <div className="rounded-2xl border border-dashed border-black/10 p-3 dark:border-white/10">
          <button onClick={() => setShowNotes((v) => !v)} aria-expanded={showNotes} className="text-[12px] font-semibold text-neutral-500 hover:text-neutral-800 dark:text-neutral-400 dark:hover:text-neutral-100">
            {showNotes ? "Hide notes ▴" : "Notes & tips ▾"}
          </button>
          {showNotes && <Markdown text={outro} className="mt-2 text-[13px]" />}
        </div>
      )}
    </div>
  );
}

/** OpenStreetMap embed framing every place the agent found. */
function MapView({ cards }: { cards: CanvasCard[] }) {
  const pts = cards.flatMap((c) =>
    ((Array.isArray(c.data.places) ? c.data.places : []) as { lat?: number; lon?: number }[])
      .filter((p) => typeof p.lat === "number" && typeof p.lon === "number")
  ) as { lat: number; lon: number }[];
  let src = "";
  if (pts.length) {
    const lats = pts.map((p) => p.lat), lons = pts.map((p) => p.lon);
    const pad = 0.02;
    const bbox = [Math.min(...lons) - pad, Math.min(...lats) - pad, Math.max(...lons) + pad, Math.max(...lats) + pad].join(",");
    src = `https://www.openstreetmap.org/export/embed.html?bbox=${bbox}&layer=mapnik&marker=${pts[0].lat},${pts[0].lon}`;
  }
  return (
    <div className="space-y-3">
      {src && (
        <iframe
          title="Trip map"
          src={src}
          loading="lazy"
          className="h-56 w-full rounded-2xl border border-black/[0.07] dark:border-white/10"
        />
      )}
      {cards.map((c) => <Card key={c.id} card={c} />)}
    </div>
  );
}

export function TripCanvas({ onClose }: { onClose: () => void }) {
  const { canvasId, activities, messageTexts, artifacts, send, isRunning } = useApp();
  const model = React.useMemo(
    () => (canvasId ? buildCanvas(activities[canvasId], messageTexts[canvasId] ?? "") : null),
    [canvasId, activities, messageTexts]
  );
  const [tab, setTab] = React.useState<CanvasTab>("itinerary");
  React.useEffect(() => {
    if (model && !model.tabs.includes(tab)) setTab(model.tabs[0]);
  }, [model, tab]);

  const placeIndex = React.useMemo(() => buildPlaceIndex(canvasId ? activities[canvasId] : undefined), [activities, canvasId]);
  if (!model) return null;
  const pdf = (artifacts[canvasId ?? ""] || []).find((a) => a.kind === "pdf" || a.url.endsWith(".pdf"));
  const sub = [
    model.itinerary.days.length ? `${model.itinerary.days.length} days` : "",
    model.budget[0] ? `₹${Math.round(Number(model.budget[0].data.grand_total) || 0).toLocaleString("en-IN")}` : "",
  ].filter(Boolean).join(" · ");

  const btn = "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12px] font-semibold transition disabled:opacity-40";
  return (
    <div className="flex h-full min-h-0 flex-col bg-neutral-50 dark:bg-neutral-950">
      {/* Header */}
      <div className="flex items-start gap-3 border-b border-black/[0.07] bg-white px-4 pb-3 pt-4 dark:border-white/10 dark:bg-neutral-900">
        <div className="min-w-0 flex-1">
          <div className="text-[10.5px] font-bold uppercase tracking-wider text-orange-500">Trip canvas</div>
          <h2 className="truncate font-display text-[16px] font-semibold text-neutral-900 dark:text-neutral-50">{model.title}</h2>
          {sub && <div className="text-[11.5px] text-neutral-500 dark:text-neutral-400">{sub}</div>}
        </div>
        <button onClick={onClose} title="Close canvas" aria-label="Close canvas" className="rounded-lg p-1.5 text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-white/10 dark:hover:text-neutral-100">
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Actions */}
      <div className="flex flex-wrap gap-2 border-b border-black/[0.07] bg-white px-4 pb-3 dark:border-white/10 dark:bg-neutral-900">
        <button disabled={isRunning} onClick={() => send("Save this trip")} className={`${btn} border border-black/10 text-neutral-700 hover:border-orange-300 hover:text-orange-600 dark:border-white/10 dark:text-neutral-200`}>
          <Save className="h-3.5 w-3.5" /> Save trip
        </button>
        {pdf ? (
          <a href={apiUrl(pdf.url)} download className={`${btn} bg-neutral-900 text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900`}>
            <Download className="h-3.5 w-3.5" /> Download PDF
          </a>
        ) : (
          <button disabled={isRunning} onClick={() => send("Save this trip and export it as a PDF")} className={`${btn} bg-neutral-900 text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200`}>
            <Download className="h-3.5 w-3.5" /> Export PDF
          </button>
        )}
      </div>

      {/* Tabs */}
      <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-black/[0.07] bg-white px-3 dark:border-white/10 dark:bg-neutral-900">
        {model.tabs.map((t) => {
          const { label, icon: Icon } = TAB_META[t];
          const active = t === tab;
          return (
            <button
              key={t}
              role="tab"
              aria-selected={active}
              onClick={() => setTab(t)}
              className={`-mb-px flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-[12.5px] font-medium transition ${
                active ? "border-orange-500 text-neutral-900 dark:text-neutral-50" : "border-transparent text-neutral-500 hover:text-neutral-800 dark:text-neutral-400 dark:hover:text-neutral-100"
              }`}
            >
              <Icon className="h-3.5 w-3.5" /> {label}
            </button>
          );
        })}
      </div>

      {/* Body */}
      <PlaceIndexContext.Provider value={placeIndex}>
      <div role="tabpanel" className="min-h-0 flex-1 overflow-y-auto p-4">
        {tab === "itinerary" && <Itinerary model={model} />}
        {tab === "weather" && (
          <div className="space-y-3">
            {model.weather.map((c) => (
              <React.Fragment key={c.id}>
                {Array.isArray(c.data.days) && <WeatherCharts days={c.data.days as Record<string, unknown>[]} />}
                <Card card={c} />
              </React.Fragment>
            ))}
          </div>
        )}
        {tab === "budget" && <div className="space-y-3">{model.budget.map((c) => <Card key={c.id} card={c} />)}</div>}
        {tab === "map" && <MapView cards={model.map} />}
      </div>
      </PlaceIndexContext.Provider>
    </div>
  );
}
