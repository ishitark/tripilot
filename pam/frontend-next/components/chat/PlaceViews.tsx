"use client";

import React from "react";
import {
  BadgeCheck, BedDouble, Castle, Church, Landmark, MapPin, Mountain, ShoppingBag, Trees,
  UtensilsCrossed, Waves, type LucideIcon,
} from "lucide-react";
import { placeKey, type PlaceIndex, type PlaceInfo } from "@/lib/places";

/* Mindtrip-style place rendering: inline chips for [[Place]] in answers (✓ only
   when the place came from a tool result) and a photo carousel of the places
   the answer mentions. Photos are Wikimedia Commons (credited below the row). */

export const PlaceIndexContext = React.createContext<PlaceIndex>(new Map());

const KIND_ICON: Record<string, LucideIcon> = {
  fort: Castle, museum: Landmark, temple: Landmark, church: Church, restaurant: UtensilsCrossed,
  beach: Waves, lake: Waves, park: Trees, viewpoint: Mountain, market: ShoppingBag, hotel: BedDouble,
};
const KIND_LABEL: Record<string, string> = {
  fort: "Fort & palace", museum: "Museum", temple: "Temple", church: "Church", restaurant: "Restaurant",
  beach: "Beach", lake: "Lake", park: "Park & garden", viewpoint: "Viewpoint", market: "Market", hotel: "Stay",
};
const iconFor = (kind?: string) => KIND_ICON[kind ?? ""] ?? MapPin;

/** Inline chip for a place name inside the answer. */
export function PlaceChip({ name }: { name: string }) {
  const idx = React.useContext(PlaceIndexContext);
  const p = idx.get(placeKey(name));
  const Icon = iconFor(p?.kind);
  const body = (
    <>
      <Icon className="mr-0.5 inline h-[0.95em] w-[0.95em] -translate-y-px text-neutral-500 dark:text-neutral-400" />
      <span className="font-semibold text-neutral-900 dark:text-neutral-50">{name}</span>
      {p && <BadgeCheck aria-label="From live data" className="ml-0.5 inline h-[0.9em] w-[0.9em] -translate-y-px text-sky-500" />}
    </>
  );
  if (!p?.url) return <span className="whitespace-nowrap">{body}</span>;
  return (
    <span className="group/place relative inline whitespace-nowrap">
      <a href={p.url} target="_blank" rel="noreferrer" className="rounded transition hover:bg-orange-50 dark:hover:bg-orange-500/10">
        {body}
      </a>
      {p.image && (
        <span className="pointer-events-none absolute bottom-full left-0 z-20 mb-1.5 hidden w-48 overflow-hidden rounded-xl border border-black/10 bg-white shadow-xl group-hover/place:block dark:border-white/10 dark:bg-neutral-900">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={p.image} alt="" className="h-28 w-full object-cover" loading="lazy" />
          <span className="block px-2.5 py-1.5 text-[11px] text-neutral-500 dark:text-neutral-400">{KIND_LABEL[p.kind] ?? "Place"} · open map ↗</span>
        </span>
      )}
    </span>
  );
}

function PhotoCard({ p }: { p: PlaceInfo }) {
  const Icon = iconFor(p.kind);
  const [broken, setBroken] = React.useState(false);
  return (
    <a
      href={p.url}
      target="_blank"
      rel="noreferrer"
      className="group w-40 shrink-0 snap-start sm:w-44"
    >
      <span className="relative block h-40 overflow-hidden rounded-2xl bg-gradient-to-br from-orange-100 to-amber-50 shadow-sm ring-1 ring-black/5 dark:from-orange-500/15 dark:to-transparent dark:ring-white/10 sm:h-44">
        {p.image && !broken ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={p.image}
            alt={p.name}
            loading="lazy"
            onError={() => setBroken(true)}
            className="h-full w-full object-cover transition duration-500 group-hover:scale-105"
          />
        ) : (
          <span className="flex h-full w-full items-center justify-center">
            <Icon className="h-9 w-9 text-orange-400/70" />
          </span>
        )}
        <BadgeCheck className="absolute right-2 top-2 h-5 w-5 rounded-full bg-white/90 p-0.5 text-sky-500 shadow dark:bg-neutral-900/90" />
      </span>
      <span className="mt-2 block truncate text-[13px] font-semibold text-neutral-900 group-hover:text-orange-600 dark:text-neutral-50">{p.name}</span>
      <span className="flex items-center gap-1 text-[11.5px] text-neutral-500 dark:text-neutral-400">
        <Icon className="h-3 w-3" /> {KIND_LABEL[p.kind] ?? "Place"}
      </span>
    </a>
  );
}

/** Photo row of the places this answer mentions (verified ones only). */
export function PlaceCarousel({ places }: { places: PlaceInfo[] }) {
  if (places.length < 2) return null;
  const withPhotos = places.some((p) => p.image);
  return (
    <div>
      <div className="-mx-1 flex snap-x gap-3 overflow-x-auto px-1 pb-2">
        {places.slice(0, 10).map((p) => <PhotoCard key={p.name} p={p} />)}
      </div>
      {withPhotos && (
        <p className="text-[10.5px] text-neutral-400">
          Photos: <a href="https://commons.wikimedia.org" target="_blank" rel="noreferrer" className="underline decoration-neutral-300">Wikimedia Commons</a> · places from Wikivoyage &amp; OpenStreetMap
        </p>
      )}
    </div>
  );
}
