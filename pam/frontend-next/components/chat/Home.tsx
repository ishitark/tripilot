"use client";

import React from "react";
import { ThreadPrimitive } from "@assistant-ui/react";
import { ArrowUpRight, CalendarDays, MapPin } from "lucide-react";
import { apiGet } from "@/lib/api";
import { useApp } from "./ChatContext";

/* Home: clean hero + composer, "this month" ideas from typical Indian travel
   seasons, and the user's recent saved trips. No stock photos to break. */

type Idea = { place: string; emoji: string; note: string };

// Typical conditions by month (climate norms, not a forecast — the agent checks real weather).
const SEASONS: Idea[][] = [
  [{ place: "Goa", emoji: "☀️", note: "Peak season · dry, ~32°C" }, { place: "Rann of Kutch", emoji: "🌕", note: "Rann Utsav · cool nights" }, { place: "Gulmarg", emoji: "❄️", note: "Deep snow · skiing" }, { place: "Alleppey", emoji: "🌴", note: "Dry · backwater cruises" }],
  [{ place: "Jaipur", emoji: "☀️", note: "Pleasant ~25°C days" }, { place: "Goa", emoji: "🏖️", note: "Dry · carnival season" }, { place: "Andaman", emoji: "🐠", note: "Calm seas · diving" }, { place: "Varanasi", emoji: "🛕", note: "Cool mornings on the ghats" }],
  [{ place: "Rishikesh", emoji: "🌊", note: "Rafting season opens" }, { place: "Hampi", emoji: "🏛️", note: "Warm · before peak heat" }, { place: "Darjeeling", emoji: "🍃", note: "First-flush tea" }, { place: "Coorg", emoji: "☕", note: "Coffee blossoms" }],
  [{ place: "Manali", emoji: "🏔️", note: "Cool · snow on high passes" }, { place: "Munnar", emoji: "🍃", note: "Escape the heat ~25°C" }, { place: "Ooty", emoji: "🌸", note: "Summer festival" }, { place: "Gangtok", emoji: "🌺", note: "Rhododendrons in bloom" }],
  [{ place: "Leh", emoji: "🏔️", note: "Roads opening · clear skies" }, { place: "Spiti", emoji: "🛣️", note: "Access opens late May" }, { place: "Shillong", emoji: "🌦️", note: "Cool pre-monsoon" }, { place: "Auli", emoji: "⛰️", note: "Mild · Himalayan views" }],
  [{ place: "Leh", emoji: "☀️", note: "Peak season · dry" }, { place: "Valley of Flowers", emoji: "🌸", note: "Opens in June" }, { place: "Coorg", emoji: "🌧️", note: "Monsoon begins · lush" }, { place: "Kodaikanal", emoji: "🌫️", note: "Misty and cool" }],
  [{ place: "Lonavala", emoji: "🌧️", note: "Monsoon waterfalls" }, { place: "Leh", emoji: "☀️", note: "Rain-shadow · stays dry" }, { place: "Cherrapunji", emoji: "🌧️", note: "Wettest · root bridges" }, { place: "Spiti", emoji: "🏜️", note: "Dry while plains get rain" }],
  [{ place: "Valley of Flowers", emoji: "🌸", note: "Peak bloom" }, { place: "Udaipur", emoji: "🌧️", note: "Lakes full after rain" }, { place: "Kerala", emoji: "🌿", note: "Monsoon Ayurveda season" }, { place: "Leh", emoji: "☀️", note: "Dry · festival time" }],
  [{ place: "Jaipur", emoji: "⛅", note: "Post-monsoon green" }, { place: "Spiti", emoji: "🍂", note: "Clear skies · season ends" }, { place: "Coorg", emoji: "🌿", note: "Waterfalls · fewer crowds" }, { place: "Mumbai", emoji: "🎉", note: "Ganesh festival" }],
  [{ place: "Goa", emoji: "⛈️", note: "Post-monsoon showers · green" }, { place: "Jaipur", emoji: "☀️", note: "Pleasant ~30°C" }, { place: "Manali", emoji: "🍂", note: "Crisp, clear days" }, { place: "Varanasi", emoji: "🪔", note: "Festive season" }],
  [{ place: "Pushkar", emoji: "🐪", note: "Camel fair" }, { place: "Goa", emoji: "☀️", note: "Season starts · dry" }, { place: "Rishikesh", emoji: "🧘", note: "Cool and clear" }, { place: "Hampi", emoji: "🏛️", note: "Pleasant ~29°C" }],
  [{ place: "Goa", emoji: "🎉", note: "Peak · dry and festive" }, { place: "Manali", emoji: "❄️", note: "First snow" }, { place: "Jaisalmer", emoji: "🏜️", note: "Desert camps · cold nights" }, { place: "Andaman", emoji: "🏝️", note: "Calm seas" }],
];

interface SavedTrip {
  id: string;
  title: string;
  destination?: string;
  start_date?: string;
  days?: number;
  budget?: number;
  thread_id?: string | null;
}

function useRecentTrips() {
  const [trips, setTrips] = React.useState<SavedTrip[]>([]);
  React.useEffect(() => {
    let live = true;
    apiGet<{ trips: SavedTrip[] }>("/api/trips")
      .then((d) => { if (live) setTrips((Array.isArray(d.trips) ? d.trips : []).slice(0, 3)); })
      .catch(() => { /* offline */ });
    return () => { live = false; };
  }, []);
  return trips;
}

export function Home({ mini, composer }: { mini?: boolean; composer: React.ReactNode }) {
  const { openThread, send } = useApp();
  const now = new Date();
  const month = now.toLocaleString("en-IN", { month: "long" });
  const ideas = SEASONS[now.getMonth()];
  const trips = useRecentTrips();

  return (
    <div className={`flex w-full flex-col items-center ${mini ? "pb-4 pt-6" : "pb-10 pt-12 md:pt-24"}`}>
      {/* Hero */}
      <span className="animate-fade-up mb-4 flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-neutral-900 to-neutral-700 text-lg text-orange-400 shadow-lg shadow-black/15 dark:from-neutral-800 dark:to-neutral-700">
        ✈
      </span>
      <h1 className={`animate-fade-up text-center font-display font-semibold tracking-tight text-neutral-900 dark:text-neutral-50 ${mini ? "text-2xl" : "text-[34px] md:text-[42px]"}`}>
        {mini ? "Hi, I'm TripPilot" : "Where to next?"}
      </h1>
      <p className="animate-fade-up mb-6 mt-2 max-w-md text-center text-[13.5px] text-neutral-500 dark:text-neutral-400" style={{ animationDelay: "60ms" }}>
        Real places, real weather, and day-by-day plans with budgets that add up.
      </p>

      <div className="animate-fade-up w-full max-w-3xl" style={{ animationDelay: "100ms" }}>{composer}</div>

      {/* This month */}
      <section className="animate-fade-up mt-6 w-full max-w-3xl" style={{ animationDelay: "160ms" }}>
        <h2 className="mb-2.5 flex items-center gap-1.5 px-1 text-[11px] font-bold uppercase tracking-wider text-neutral-400">
          <CalendarDays className="h-3.5 w-3.5" /> Good in {month}
        </h2>
        <div className={`grid gap-2.5 ${mini ? "grid-cols-2" : "grid-cols-2 md:grid-cols-4"}`}>
          {ideas.map((i) => (
            <ThreadPrimitive.Suggestion
              key={i.place}
              prompt={`Plan 3 days in ${i.place} in ${month}, budget ₹20k for 2 people`}
              send
              className="group flex flex-col items-start rounded-2xl border border-black/[0.07] bg-white p-3.5 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-orange-300 hover:shadow-md dark:border-white/10 dark:bg-neutral-900"
            >
              <span className="text-xl leading-none">{i.emoji}</span>
              <span className="mt-2.5 font-display text-[14px] font-semibold text-neutral-900 dark:text-neutral-50">{i.place}</span>
              <span className="mt-0.5 text-[11.5px] leading-snug text-neutral-500 dark:text-neutral-400">{i.note}</span>
            </ThreadPrimitive.Suggestion>
          ))}
        </div>
      </section>

      {/* Recent trips */}
      {trips.length > 0 && (
        <section className="animate-fade-up mt-6 w-full max-w-3xl" style={{ animationDelay: "220ms" }}>
          <h2 className="mb-2.5 flex items-center gap-1.5 px-1 text-[11px] font-bold uppercase tracking-wider text-neutral-400">
            <MapPin className="h-3.5 w-3.5" /> Recent trips
          </h2>
          <div className="divide-y divide-black/[0.05] overflow-hidden rounded-2xl border border-black/[0.07] bg-white dark:divide-white/[0.06] dark:border-white/10 dark:bg-neutral-900">
            {trips.map((t) => (
              <button
                key={t.id}
                onClick={() => (t.thread_id ? openThread(t.thread_id) : send(`Show my saved trip "${t.title}" (${t.id})`))}
                className="group flex w-full items-center gap-3 px-4 py-3 text-left transition hover:bg-neutral-50 dark:hover:bg-white/[0.04]"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13.5px] font-medium text-neutral-900 dark:text-neutral-50">{t.title}</span>
                  <span className="block truncate text-[11.5px] text-neutral-500 dark:text-neutral-400">
                    {[t.destination, t.start_date, t.days ? `${t.days} days` : "", t.budget ? `₹${Number(t.budget).toLocaleString("en-IN")}` : ""]
                      .filter(Boolean).join(" · ")}
                  </span>
                </span>
                <ArrowUpRight className="h-4 w-4 shrink-0 text-neutral-300 transition group-hover:text-orange-500" />
              </button>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
