import {
  Bell, Bot, Brain, CalendarPlus, Car, CarTaxiFront, CloudSun, FileDown,
  Hotel, IndianRupee, Mail, MapPin, Save, Wallet, Wrench, AlertTriangle,
} from "lucide-react";

// Icon + friendly label per tool (spec: lib/tool-meta.ts icon map).
export const TOOL_META: Record<string, { icon: typeof Wrench; label: (args: unknown) => string }> = {
  weather_forecast: { icon: CloudSun, label: (a) => `Weather: ${str(a, "city")} ${str(a, "start_date")}` },
  climate_typical: { icon: CloudSun, label: (a) => `Climate: ${str(a, "city")}` },
  destination_guide: { icon: MapPin, label: (a) => `Guide: ${str(a, "place")}` },
  nearby_places: { icon: MapPin, label: (a) => `${cap(str(a, "kind") || "places")} near ${str(a, "city")}` },
  travel_distance: { icon: Car, label: (a) => `Route: ${str(a, "from_place")} → ${str(a, "to_place")}` },
  currency: { icon: IndianRupee, label: (a) => `Convert ${str(a, "amount")} ${str(a, "from_cur")}` },
  budget_calc: { icon: Wallet, label: () => "Checking budget math" },
  save_trip: { icon: Save, label: (a) => `Saving trip: ${str(a, "title")}` },
  update_trip: { icon: Save, label: () => "Updating trip" },
  get_trip: { icon: Save, label: () => "Reading saved trip" },
  list_trips: { icon: Save, label: () => "Listing trips" },
  create_packing_list: { icon: Save, label: () => "Packing for the weather" },
  export_itinerary: { icon: FileDown, label: () => "Exporting itinerary" },
  create_calendar_file: { icon: CalendarPlus, label: () => "Building calendar file" },
  email_itinerary: { icon: Mail, label: (a) => `Emailing itinerary to ${str(a, "to")}` },
  set_reminder: { icon: Bell, label: (a) => `Reminder: ${str(a, "when")}` },
  book_hotel: { icon: Hotel, label: (a) => `Hotel: ${str(a, "area")}` },
  book_cab: { icon: CarTaxiFront, label: (a) => `Cab: ${str(a, "from_place")} → ${str(a, "to_place")}` },
  web_lookup: { icon: Wrench, label: (a) => `Searching: ${str(a, "query")}` },
  calculator: { icon: Wallet, label: () => "Calculating" },
  page_reader: { icon: Wrench, label: (a) => `Reading: ${str(a, "url").slice(0, 60)}` },
  weather: { icon: CloudSun, label: (a) => `Weather now: ${str(a, "city")}` },
  time_now: { icon: Wrench, label: () => "Checking time" },
  gmail_send: { icon: Mail, label: (a) => `Email to ${str(a, "to")}` },
};

export const SUBAGENT_ICON = Bot;
export const THINKING_ICON = Brain;
export const ERROR_ICON = AlertTriangle;

function str(a: unknown, k: string): string {
  if (a && typeof a === "object") {
    const v = (a as Record<string, unknown>)[k];
    return typeof v === "string" || typeof v === "number" ? String(v) : "";
  }
  return "";
}

function cap(s: string): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "Places";
}

export function toolLabel(tool: string, args: unknown): string {
  const m = TOOL_META[tool];
  return m ? m.label(args) : `Running ${tool}`;
}

export function toolIcon(tool: string) {
  return TOOL_META[tool]?.icon ?? Wrench;
}
