"use client";

import React, { memo, useCallback, useEffect, useState } from "react";
import { apiDelete, apiGet, apiUrl } from "@/lib/api";
import { useApp } from "../chat/ChatContext";

interface SavedTrip {
  id: string;
  title: string;
  destination?: string;
  start_date?: string;
  days?: number;
  budget?: number;
}

function useSavedTrips(tick: number) {
  const [trips, setTrips] = useState<SavedTrip[]>([]);
  useEffect(() => {
    let live = true;
    apiGet<{ trips: SavedTrip[] }>("/api/trips")
      .then((d) => { if (live) setTrips(Array.isArray(d.trips) ? d.trips : []); })
      .catch(() => { if (live) setTrips([]); });
    return () => { live = false; };
  }, [tick]);
  return trips;
}

interface Fact { id: string; text: string; saved: string }

/** Long-term memory: what TripPilot remembers across chats (view + forget). */
function MemorySection({ tick }: { tick: number }) {
  const { isRunning } = useApp();
  const [facts, setFacts] = useState<Fact[]>([]);
  const load = useCallback(() => {
    apiGet<{ facts: Fact[] }>("/api/memory").then((d) => setFacts(d.facts)).catch(() => {});
  }, []);
  // Reload when asked, and after each run (the agent may have remembered something).
  useEffect(load, [load, tick, isRunning]);
  const forget = async (id: string) => {
    setFacts((f) => f.filter((x) => x.id !== id));
    try { await apiDelete(`/api/memory/${id}`); } catch { load(); }
  };
  return (
    <section aria-labelledby="memory-h" className="mb-4">
      <h3 id="memory-h" className="mb-2 text-[11px] font-bold uppercase tracking-wider text-neutral-400">
        What I remember
      </h3>
      {facts.length === 0 ? (
        <p className="text-xs text-neutral-400">
          Nothing yet. Tell me a lasting preference, or type <code>/remember I&apos;m vegetarian</code>.
        </p>
      ) : (
        <ul className="space-y-1">
          {facts.map((f) => (
            <li key={f.id} className="group flex items-start gap-2 rounded-lg px-2 py-1.5 text-xs text-neutral-700 hover:bg-neutral-50 dark:text-neutral-200 dark:hover:bg-white/[0.04]">
              <span className="min-w-0 flex-1 break-words">{f.text}</span>
              <button
                type="button"
                onClick={() => forget(f.id)}
                aria-label={`Forget: ${f.text}`}
                title="Forget this"
                className="shrink-0 rounded px-1 text-neutral-400 opacity-60 transition hover:text-red-600 group-hover:opacity-100 focus-visible:opacity-100"
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function destinationEmoji(dest?: string): string {
  if (!dest) return "🧳";
  const d = dest.toLowerCase();
  if (/goa|beach|baga|palolem/.test(d)) return "🏖️";
  if (/manali|himalaya|snow|trek/.test(d)) return "🏔️";
  if (/rajasthan|jaipur|jaisalmer|udaipur/.test(d)) return "🏰";
  if (/kerala|coorg|ooty|munnar/.test(d)) return "🌿";
  if (/mumbai|delhi|bangalore|hyderabad/.test(d)) return "🏙️";
  if (/agra|varanasi|rishikesh/.test(d)) return "🛕";
  return "🗺️";
}

export const TripPanel = memo(function TripPanel() {
  const { artifacts, trips, openThread } = useApp();
  const [tick, setTick] = useState(0);
  const saved = useSavedTrips(tick);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  const downloads = Object.values(artifacts).flat();
  const sessionTrips = Object.values(trips).flat();
  const seen = new Set<string>();
  const uniqSession = sessionTrips.filter(
    (t) => t.trip_id && !seen.has(t.trip_id) && (seen.add(t.trip_id), true)
  );

  return (
    <aside
      aria-label="Trip panel"
      className="tp-scroll hidden w-72 shrink-0 overflow-y-auto rounded-2xl border border-black/[0.08] dark:border-white/10 bg-white dark:bg-neutral-900 p-4 shadow-lg lg:block"
    >
      {/* Header */}
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-display text-sm font-bold text-neutral-900 dark:text-neutral-50">Saved Trips</h2>
        <button
          onClick={refresh}
          title="Refresh saved trips"
          className="rounded-lg px-2 py-1 text-xs text-neutral-500 dark:text-neutral-400 transition hover:bg-neutral-100 dark:hover:bg-white/10 hover:text-neutral-700 dark:hover:text-neutral-100"
        >
          ↻ Refresh
        </button>
      </div>

      {/* Saved trips */}
      {saved.length === 0 ? (
        <div className="mb-4 rounded-xl border border-dashed border-neutral-200 dark:border-white/10 bg-neutral-50 dark:bg-white/[0.04] px-4 py-6 text-center">
          <div className="text-2xl">🧳</div>
          <p className="mt-1.5 text-xs text-neutral-400">
            Ask TripPilot to <span className="font-medium text-neutral-600 dark:text-neutral-300">&quot;save it&quot;</span> to see trips here.
          </p>
        </div>
      ) : (
        <ul className="mb-4 space-y-2">
          {saved.map((t) => (
            <li key={t.id}>
              <button
                onClick={() => openThread(t.id)}
                className="card-lift group w-full overflow-hidden rounded-xl border border-black/[0.07] dark:border-white/10 bg-white dark:bg-neutral-900 text-left shadow-sm"
              >
                {/* Destination color band */}
                <div className="flex items-center gap-2.5 bg-gradient-to-r from-neutral-50 dark:from-white/[0.04] to-white dark:to-transparent px-3 pt-3 pb-2">
                  <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-neutral-100 dark:bg-white/10 text-base">
                    {destinationEmoji(t.destination)}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-semibold text-neutral-800 dark:text-neutral-100 group-hover:text-orange-600 transition">
                      {t.title}
                    </div>
                    <div className="truncate text-[11px] text-neutral-400">
                      {[t.destination, t.start_date, t.days ? `${t.days}d` : ""]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                  </div>
                </div>

                {/* Budget bar */}
                {t.budget ? (
                  <div className="px-3 pb-3">
                    <div className="flex items-center justify-between text-[11px] text-neutral-500 dark:text-neutral-400 mb-1">
                      <span>Budget</span>
                      <span className="font-semibold text-neutral-700 dark:text-neutral-200">
                        ₹{Number(t.budget).toLocaleString("en-IN")}
                      </span>
                    </div>
                    <div className="h-1.5 overflow-hidden rounded-full bg-neutral-100 dark:bg-white/10">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-orange-400 to-orange-500"
                        style={{ width: `${Math.min(100, (Number(t.budget) / 20000) * 100)}%` }}
                      />
                    </div>
                    {t.destination && (
                      <span
                        role="link"
                        tabIndex={0}
                        onClick={(e) => {
                          e.stopPropagation();
                          window.open(
                            "https://www.google.com/maps/search/?api=1&query=" +
                              encodeURIComponent(t.destination || ""),
                            "_blank"
                          );
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.stopPropagation();
                            window.open(
                              "https://www.google.com/maps/search/?api=1&query=" +
                                encodeURIComponent(t.destination || ""),
                              "_blank"
                            );
                          }
                        }}
                        className="mt-1.5 inline-block text-[11px] font-medium text-neutral-500 dark:text-neutral-400 hover:text-orange-600 transition cursor-pointer"
                      >
                        🗺 View on Map ↗
                      </span>
                    )}
                  </div>
                ) : null}
              </button>
            </li>
          ))}
        </ul>
      )}

      {/* This session */}
      {uniqSession.length > 0 && (
        <>
          <div className="mb-2 text-[11px] font-bold uppercase tracking-wider text-neutral-400">
            This session
          </div>
          <ul className="mb-4 space-y-1">
            {uniqSession.map((t) => (
              <li
                key={t.trip_id}
                className="rounded-xl bg-emerald-50 dark:bg-emerald-500/10 px-3 py-2 text-xs font-semibold text-emerald-800 dark:text-emerald-300 ring-1 ring-emerald-200/70 dark:ring-emerald-500/30"
              >
                ✓ {t.title}{" "}
                <code className="font-mono text-[10px] opacity-60">{t.trip_id}</code>
              </li>
            ))}
          </ul>
        </>
      )}

      <MemorySection tick={tick} />

      {/* Downloads */}
      <div className="mb-2 text-[11px] font-bold uppercase tracking-wider text-neutral-400">
        Downloads
      </div>
      {downloads.length === 0 ? (
        <p className="mb-3 text-xs text-neutral-400">PDF / calendar files appear here.</p>
      ) : (
        <ul className="mb-3 space-y-1.5">
          {downloads.map((a, i) => (
            <li key={`${a.url}-${i}`}>
              <a
                href={apiUrl(a.url)}
                download
                className="flex items-center gap-2 rounded-xl border border-black/[0.07] dark:border-white/10 bg-neutral-50 dark:bg-white/[0.04] px-3 py-2 text-xs font-medium text-neutral-700 dark:text-neutral-200 shadow-sm transition hover:border-orange-200 hover:text-orange-600 hover:bg-orange-50 dark:hover:bg-orange-500/10"
              >
                <span className="text-sm">⬇</span>
                <span className="truncate">{a.name}</span>
              </a>
            </li>
          ))}
        </ul>
      )}

      {/* Footer note */}
      <p className="rounded-xl bg-neutral-50 dark:bg-white/[0.04] px-3 py-2.5 text-[11px] leading-relaxed text-neutral-400 ring-1 ring-black/[0.05] dark:ring-white/10">
        Bookings are simulated — no payment is ever made. Email, reminders and bookings always pause for your approval.
      </p>
    </aside>
  );
});
