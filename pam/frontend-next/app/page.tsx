"use client";

import React, { useEffect, useState } from "react";
import { ChatProvider, useApp } from "@/components/chat/ChatContext";
import { API, apiGet, apiPost } from "@/lib/api";
import { ThreadView } from "@/components/chat/Messages";
import { TripPanel } from "@/components/trip/TripPanel";
import { TripCanvas } from "@/components/trip/TripCanvas";
import { AssistantModalPrimitive, ThreadListItemPrimitive, ThreadListPrimitive, useAuiState } from "@assistant-ui/react";
import { Menu, X, Moon, Sun, Luggage, Plus, Pencil, Archive, ArchiveRestore, ChevronRight, Minimize2, Bell } from "lucide-react";

function shortModel(sel: string) {
  const m = sel.split("||")[1] || sel;
  return m.length > 28 ? m.slice(0, 27) + "…" : m;
}

function chatIcon(title: string): string {
  const t = (title || "").toLowerCase();
  if (/fort|castle|palace|qila/.test(t)) return "🏰";
  if (/beach|goa|gokarna|baga/.test(t)) return "🏖️";
  if (/temple|mandir|church|mosque|gurudwara|darshan/.test(t)) return "🛕";
  if (/lake|river|waterfall/.test(t)) return "🌊";
  if (/park|garden|valley|forest|sanctuary/.test(t)) return "🌳";
  if (/museum|heritage|monument/.test(t)) return "🏛️";
  if (/market|mall|shopping|bazaar/.test(t)) return "🛍️";
  if (/mountain|snow|manali|himalaya|trek|ski/.test(t)) return "🏔️";
  if (/food|restaurant|cuisine|thali/.test(t)) return "🍽️";
  if (/hotel|stay|resort/.test(t)) return "🏨";
  if (/flight|airport|plane/.test(t)) return "✈️";
  if (/train|railway/.test(t)) return "🚂";
  if (/weather|rain|monsoon/.test(t)) return "🌦️";
  if (/budget|price|cost|cheap/.test(t)) return "💰";
  if (/map|route|distance|drive/.test(t)) return "🗺️";
  return "🧳";
}

/* ─── Offline banner ─────────────────────────────────────────── */
function OfflineBanner() {
  const [online, setOnline] = useState(true);
  useEffect(() => {
    const up = () => setOnline(true);
    const down = () => setOnline(false);
    setOnline(typeof navigator === "undefined" ? true : navigator.onLine);
    window.addEventListener("online", up);
    window.addEventListener("offline", down);
    return () => { window.removeEventListener("online", up); window.removeEventListener("offline", down); };
  }, []);
  if (online) return null;
  return (
    <div role="alert" className="w-full bg-amber-50 px-4 py-2 text-center text-xs font-semibold text-amber-700 border-b border-amber-200 dark:bg-amber-900/30 dark:text-amber-300 dark:border-amber-800">
      ⚡ You&apos;re offline — TripPilot needs the backend on 127.0.0.1:8101
    </div>
  );
}

/* ─── Cold-start banner (Render free sleeps after idle; first request takes ~30-60 s) ─── */
function WakingBanner() {
  const [waking, setWaking] = useState(false);
  useEffect(() => {
    let stop = false;
    const slow = setTimeout(() => { if (!stop) setWaking(true); }, 2000);
    const ping = async () => {
      while (!stop) {
        try {
          const r = await fetch(`${API}/api/health`, { cache: "no-store" });
          if (r.ok) break;
        } catch { /* still asleep */ }
        await new Promise((res) => setTimeout(res, 3000));
      }
      clearTimeout(slow);
      if (!stop) setWaking(false);
    };
    ping();
    return () => { stop = true; clearTimeout(slow); };
  }, []);
  if (!waking) return null;
  return (
    <div role="status" className="w-full bg-sky-50 px-4 py-2 text-center text-xs font-semibold text-sky-700 border-b border-sky-200 dark:bg-sky-900/30 dark:text-sky-300 dark:border-sky-800">
      ⏳ Waking up the demo server (free hosting sleeps when idle). This takes up to a minute, then it stays fast.
    </div>
  );
}

/* ─── Logo mark ──────────────────────────────────────────────── */
function LogoMark({ size = "md" }: { size?: "sm" | "md" | "lg" }) {
  const sz = size === "sm" ? "h-5 w-5 text-[10px]" : size === "lg" ? "h-9 w-9 text-base" : "h-7 w-7 text-[13px]";
  return (
    <span className={`inline-flex shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-neutral-900 to-neutral-700 font-black text-orange-400 shadow-sm ${sz}`}>
      ✈
    </span>
  );
}

/* ─── Thread list row (assistant-ui ThreadListItem) ─────────── */
type TripMeta = { destination?: string; start_date?: string; days?: number; budget?: number } | null;

/** Sidebar search: the query, plus chats whose messages match it (server search). */
const ThreadSearch = React.createContext<{ q: string; hits: Set<string> }>({ q: "", hits: new Set() });

function ThreadRowItem({ onPick }: { onPick?: () => void }) {
  const { q, hits } = React.useContext(ThreadSearch);
  const { renameThread } = useApp();
  const id = useAuiState((s) => s.threadListItem.id);
  const title = useAuiState((s) => s.threadListItem.title) || "";
  const archived = useAuiState((s) => s.threadListItem.status === "archived");
  const trip = useAuiState((s) => (s.threadListItem.custom?.trip ?? null) as TripMeta);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title);
  const inputRef = React.useRef<HTMLInputElement>(null);
  // The composer grabs focus on re-render; take it back once the rename box is up.
  useEffect(() => {
    if (!editing) return;
    const t = setTimeout(() => { inputRef.current?.focus(); inputRef.current?.select(); }, 30);
    return () => clearTimeout(t);
  }, [editing]);
  if (q && !title.toLowerCase().includes(q.toLowerCase()) && !hits.has(id)) return null;

  if (editing) {
    const commit = () => { setEditing(false); if (draft.trim() && draft !== title) renameThread(id, draft); };
    return (
      <div className="px-1 py-1">
        <input
          ref={inputRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (e.key === "Enter") { e.preventDefault(); commit(); }
            if (e.key === "Escape") setEditing(false);
          }}
          aria-label="Chat name"
          className="w-full rounded-lg border border-orange-500/50 bg-white/[0.08] px-2 py-1.5 text-[13px] text-white outline-none"
        />
      </div>
    );
  }
  const rowBtn = "hidden shrink-0 px-1.5 text-neutral-600 transition group-hover:block";
  return (
    <ThreadListItemPrimitive.Root className="group flex items-center rounded-xl text-neutral-400 transition-all duration-150 hover:bg-white/[0.06] hover:text-neutral-200 data-[active]:bg-white/[0.1] data-[active]:text-white">
      <ThreadListItemPrimitive.Trigger
        onClick={onPick}
        title={title}
        className="min-w-0 flex-1 truncate px-2.5 py-2 text-left"
      >
        <span className="flex items-center gap-1.5">
          <span className="shrink-0 text-[13px]">{chatIcon(title)}</span>
          <span className="truncate text-[13px]"><ThreadListItemPrimitive.Title fallback="New chat" /></span>
        </span>
        {trip && (trip.destination || trip.start_date || trip.budget) && (
          <span className="mt-0.5 block truncate text-[11px] font-normal text-neutral-600">
            {[trip.destination, trip.start_date, trip.days ? `${trip.days}d` : "",
              trip.budget ? `₹${Number(trip.budget).toLocaleString("en-IN")}` : ""]
              .filter(Boolean).join(" · ")}
          </span>
        )}
      </ThreadListItemPrimitive.Trigger>
      <button
        title="Rename"
        aria-label={`Rename ${title}`}
        onClick={(e) => { e.stopPropagation(); setDraft(title); setEditing(true); }}
        className={`${rowBtn} hover:text-neutral-200`}
      >
        <Pencil className="h-3 w-3" />
      </button>
      {archived ? (
        <ThreadListItemPrimitive.Unarchive title="Restore" aria-label={`Restore ${title}`} className={`${rowBtn} hover:text-neutral-200`}>
          <ArchiveRestore className="h-3 w-3" />
        </ThreadListItemPrimitive.Unarchive>
      ) : (
        <ThreadListItemPrimitive.Archive title="Archive" aria-label={`Archive ${title}`} className={`${rowBtn} hover:text-neutral-200`}>
          <Archive className="h-3 w-3" />
        </ThreadListItemPrimitive.Archive>
      )}
      <ThreadListItemPrimitive.Delete
        title="Delete chat"
        aria-label={`Delete ${title}`}
        className={`${rowBtn} pr-2.5 hover:text-red-400`}
      >✕</ThreadListItemPrimitive.Delete>
    </ThreadListItemPrimitive.Root>
  );
}

/* ─── Notifications: background / scheduled runs that finished or need you ── */
interface NoteItem { id: number; kind: string; message: string; thread_id: string; read: number; created_at: string }

function NotificationBell() {
  const { openThread } = useApp();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<NoteItem[]>([]);
  const [unread, setUnread] = useState(0);
  const load = React.useCallback(() => {
    apiGet<{ items: NoteItem[]; unread: number }>("/api/notifications")
      .then((d) => { setItems(d.items); setUnread(d.unread); })
      .catch(() => {});
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, [load]);
  const pick = async (n: NoteItem) => {
    setOpen(false);
    try { await apiPost("/api/notifications/read", { ids: [n.id] }); } catch { /* offline */ }
    load();
    if (n.thread_id) openThread(n.thread_id);
  };
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => { setOpen((v) => !v); load(); }}
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        aria-expanded={open}
        aria-controls="tp-notes"
        title="Notifications"
        className="relative flex h-8 w-8 items-center justify-center rounded-full border border-black/10 bg-white text-neutral-600 shadow-sm transition hover:border-orange-300 hover:text-orange-600 dark:border-white/10 dark:bg-neutral-800 dark:text-neutral-300"
      >
        <Bell className="h-3.5 w-3.5" />
        {unread > 0 && (
          <span className="absolute -right-1 -top-1 min-w-[16px] rounded-full bg-orange-500 px-1 text-center text-[10px] font-bold leading-4 text-white">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div id="tp-notes" role="dialog" aria-label="Notifications"
          className="absolute right-0 top-10 z-50 w-80 overflow-hidden rounded-2xl border border-black/[0.08] bg-white shadow-2xl dark:border-white/10 dark:bg-neutral-900">
          <div className="border-b border-black/[0.06] px-4 py-2.5 text-[12px] font-semibold text-neutral-700 dark:border-white/10 dark:text-neutral-200">
            Background tasks
          </div>
          {items.length === 0 ? (
            <p className="px-4 py-5 text-center text-xs text-neutral-400">
              Nothing yet. Try <code>/background</code> or <code>/schedule</code>.
            </p>
          ) : (
            <ul className="max-h-80 overflow-y-auto py-1">
              {items.map((n) => (
                <li key={n.id}>
                  <button type="button" onClick={() => pick(n)}
                    className={`w-full px-4 py-2.5 text-left text-[12.5px] leading-snug transition hover:bg-neutral-50 dark:hover:bg-white/[0.04] ${n.read ? "text-neutral-500" : "font-medium text-neutral-800 dark:text-neutral-100"}`}>
                    {n.message}
                    <span className="mt-0.5 block text-[10.5px] font-normal text-neutral-400">
                      {new Date(n.created_at).toLocaleString()}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/* ─── Sidebar content (shared by desktop & mobile drawer) ──── */
function SidebarContent({ onClose }: { onClose?: () => void }) {
  const { threads } = useApp();
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Set<string>>(new Set());
  const [showArchived, setShowArchived] = useState(false);
  // Also match message text, not only titles (debounced server search).
  useEffect(() => {
    const s = q.trim();
    if (s.length < 2) { setHits(new Set()); return; }
    const t = setTimeout(() => {
      apiGet<{ results: { thread_id: string }[] }>(`/api/threads/search?q=${encodeURIComponent(s)}`)
        .then((d) => setHits(new Set(d.results.map((r) => r.thread_id))))
        .catch(() => {});
    }, 250);
    return () => clearTimeout(t);
  }, [q]);
  const search = React.useMemo(() => ({ q, hits }), [q, hits]);
  const archivedCount = threads.filter((t) => t.archived).length;

  return (
    <div className="flex h-full flex-col bg-neutral-950">
      {/* Header */}
      <div className="flex items-center gap-2.5 px-4 py-5">
        <LogoMark size="md" />
        <span className="font-display text-[15px] font-semibold tracking-tight text-white flex-1">TripPilot</span>
        {onClose && (
          <button onClick={onClose} className="rounded-lg p-1 text-neutral-500 hover:text-neutral-300 transition">
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      <ThreadListPrimitive.Root className="flex-1 overflow-y-auto px-3 pb-3">
        {/* New chat */}
        <ThreadListPrimitive.New
          onClick={onClose}
          className="mb-3 flex w-full items-center justify-center gap-1.5 rounded-xl bg-orange-500 px-3 py-2.5 text-sm font-semibold text-white shadow-md shadow-orange-900/20 transition hover:bg-orange-400 active:scale-[0.98]"
        >
          <Plus className="h-4 w-4" /> New chat
        </ThreadListPrimitive.New>

        {/* Search */}
        <div className="relative mb-3">
          <span className="pointer-events-none absolute inset-y-0 left-2.5 flex items-center text-neutral-500 text-xs">⌕</span>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search chats"
            aria-label="Search chats"
            className="w-full rounded-xl border border-white/10 bg-white/[0.06] pl-7 pr-3 py-2 text-sm text-neutral-300 outline-none placeholder:text-neutral-600 focus:border-orange-500/50 focus:bg-white/[0.09] transition"
          />
        </div>

        {/* Thread list */}
        <div className="space-y-0.5">
          {threads.length === 0 && (
            <div className="px-2 py-4 text-xs text-neutral-600 text-center">No chats yet</div>
          )}
          <ThreadSearch.Provider value={search}>
            <ThreadListPrimitive.Items components={{ ThreadListItem: () => <ThreadRowItem onPick={onClose} /> }} />
            {archivedCount > 0 && (
              <div className="pt-3">
                <button
                  onClick={() => setShowArchived((v) => !v)}
                  aria-expanded={showArchived}
                  className="flex w-full items-center gap-1 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider text-neutral-600 transition hover:text-neutral-400"
                >
                  <ChevronRight className={`h-3 w-3 transition ${showArchived ? "rotate-90" : ""}`} />
                  Archived · {archivedCount}
                </button>
                {showArchived && (
                  <ThreadListPrimitive.Items archived components={{ ThreadListItem: () => <ThreadRowItem onPick={onClose} /> }} />
                )}
              </div>
            )}
          </ThreadSearch.Provider>
        </div>
      </ThreadListPrimitive.Root>

      {/* Footer */}
      <div className="border-t border-white/[0.06] px-4 py-3 text-[11px] text-neutral-600">
        Real places · real weather · estimated costs
      </div>
    </div>
  );
}

/* ─── Desktop sidebar ────────────────────────────────────────── */
function Sidebar() {
  return (
    <aside className="hidden w-64 shrink-0 md:flex flex-col h-full">
      <SidebarContent />
    </aside>
  );
}

/* ─── Mobile drawer ──────────────────────────────────────────── */
function MobileDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  useEffect(() => {
    if (open) document.body.style.overflow = "hidden";
    else document.body.style.overflow = "";
    return () => { document.body.style.overflow = ""; };
  }, [open]);

  if (!open) return null;
  return (
    <>
      {/* Backdrop */}
      <div
        className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm md:hidden"
        onClick={onClose}
        aria-hidden
      />
      {/* Drawer */}
      <div className="fixed inset-y-0 left-0 z-50 w-72 md:hidden" style={{ animation: "slideInLeft 0.25s ease-out both" }}>
        <SidebarContent onClose={onClose} />
      </div>
    </>
  );
}

/* ─── Topbar ─────────────────────────────────────────────────── */
function Topbar({ onTrip, onMenu, darkMode, onToggleDark }: {
  onTrip: () => void;
  onMenu: () => void;
  darkMode: boolean;
  onToggleDark: () => void;
}) {
  const { isRunning, modelSel, setModelSel, providers, setMode } = useApp();
  const winBtn =
    "flex h-8 w-8 items-center justify-center rounded-lg text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-white/10 dark:hover:text-neutral-100";
  return (
    <div className="flex w-full max-w-3xl items-center justify-between gap-3 px-4 py-3">
      <div className="flex items-center gap-2">
        {/* Hamburger — mobile only */}
        <button
          onClick={onMenu}
          className="flex h-8 w-8 items-center justify-center rounded-lg text-neutral-500 transition hover:bg-neutral-100 dark:hover:bg-white/10 dark:text-neutral-400 md:hidden"
          aria-label="Open menu"
        >
          <Menu className="h-4 w-4" />
        </button>
        <span className="flex items-center gap-2 font-display text-[15px] font-semibold text-neutral-900 dark:text-white">
          <LogoMark size="sm" />
          TripPilot
        </span>
      </div>
      <span className="flex items-center gap-2">
        {isRunning && (
          <span aria-live="polite" className="flex items-center gap-1.5 text-xs text-neutral-400">
            <span className="typing-dot inline-block h-1.5 w-1.5 rounded-full bg-orange-400" />
            <span className="typing-dot inline-block h-1.5 w-1.5 rounded-full bg-orange-400" style={{ animationDelay: "180ms" }} />
            working
          </span>
        )}
        <select
          value={modelSel}
          onChange={(e) => setModelSel(e.target.value)}
          title="Model"
          className="max-w-[9rem] cursor-pointer truncate rounded-full border border-black/10 bg-white px-3 py-1.5 text-xs font-medium text-neutral-600 shadow-sm outline-none hover:border-orange-300 transition dark:bg-neutral-800 dark:border-white/10 dark:text-neutral-300"
        >
          {!providers && <option value={modelSel}>TripPilot</option>}
          {providers?.providers.map((p) => (
            <optgroup key={p.id} label={`${p.configured ? "✓" : "✗"} ${p.label}`}>
              {p.models.map((m) => (
                <option key={`${p.id}||${m.id}`} value={`${p.id}||${m.id}`} disabled={!p.configured}>
                  {shortModel(`${p.id}||${m.id}`)}
                </option>
              ))}
            </optgroup>
          ))}
        </select>

        {/* Dark mode toggle */}
        <button
          onClick={onToggleDark}
          title={darkMode ? "Switch to light mode" : "Switch to dark mode"}
          className="flex h-8 w-8 items-center justify-center rounded-full border border-black/10 bg-white shadow-sm transition hover:border-orange-300 dark:bg-neutral-800 dark:border-white/10 dark:hover:border-orange-400"
        >
          {darkMode ? <Sun className="h-3.5 w-3.5 text-amber-400" /> : <Moon className="h-3.5 w-3.5 text-neutral-500" />}
        </button>

        <button
          title="Saved trips"
          onClick={onTrip}
          className="hidden sm:flex items-center gap-1.5 rounded-full border border-black/10 bg-white px-3 py-1.5 text-xs font-medium text-neutral-600 shadow-sm transition hover:border-orange-300 hover:text-orange-600 dark:bg-neutral-800 dark:border-white/10 dark:text-neutral-300"
        >
          <Luggage className="h-3.5 w-3.5" />
          <span>Trips</span>
        </button>
        <NotificationBell />

        {/* Window controls: back to the floating panel, or close to the bubble */}
        <span className="ml-1 flex items-center gap-0.5 border-l border-black/10 pl-2 dark:border-white/10">
          <button onClick={() => setMode("mini")} title="Minimize to panel" aria-label="Minimize to panel" className={winBtn}>
            <Minimize2 className="h-4 w-4" />
          </button>
          <button onClick={() => setMode("bubble")} title="Close" aria-label="Close TripPilot" className={winBtn}>
            <X className="h-4 w-4" />
          </button>
        </span>
      </span>
    </div>
  );
}

/* ─── Mobile bottom nav ──────────────────────────────────────── */
function BottomNav({ onMenu, onTrip, darkMode, onToggleDark }: {
  onMenu: () => void;
  onTrip: () => void;
  darkMode: boolean;
  onToggleDark: () => void;
}) {
  const { newChat, isRunning } = useApp();
  return (
    <nav className="fixed bottom-0 inset-x-0 z-30 flex items-center justify-around border-t border-black/[0.08] bg-white px-2 py-2 pb-[env(safe-area-inset-bottom)] md:hidden dark:bg-neutral-950 dark:border-white/[0.08]">
      <button
        onClick={onMenu}
        className="flex flex-col items-center gap-0.5 rounded-xl px-3 py-1.5 text-neutral-500 transition hover:text-orange-500 dark:text-neutral-400"
      >
        <Menu className="h-5 w-5" />
        <span className="text-[10px] font-medium">Chats</span>
      </button>

      <button
        onClick={newChat}
        className="flex h-11 w-11 items-center justify-center rounded-full bg-gradient-to-br from-orange-500 to-orange-600 text-white shadow-lg shadow-orange-500/30 transition hover:scale-105 active:scale-95"
        aria-label="New chat"
      >
        <Plus className="h-5 w-5" />
      </button>

      <button
        onClick={onTrip}
        className="flex flex-col items-center gap-0.5 rounded-xl px-3 py-1.5 text-neutral-500 transition hover:text-orange-500 dark:text-neutral-400"
      >
        <Luggage className="h-5 w-5" />
        <span className="text-[10px] font-medium">Trips</span>
      </button>

      <button
        onClick={onToggleDark}
        className="flex flex-col items-center gap-0.5 rounded-xl px-3 py-1.5 text-neutral-500 transition hover:text-orange-500 dark:text-neutral-400"
      >
        {darkMode ? <Sun className="h-5 w-5 text-amber-400" /> : <Moon className="h-5 w-5" />}
        <span className="text-[10px] font-medium">{darkMode ? "Light" : "Dark"}</span>
      </button>
    </nav>
  );
}

/* ─── Full layout ────────────────────────────────────────────── */
function FullView({
  onTrip, onMenu, darkMode, onToggleDark,
}: {
  onTrip: () => void;
  onMenu: () => void;
  darkMode: boolean;
  onToggleDark: () => void;
}) {
  return (
    <div className="relative flex h-full w-full overflow-hidden bg-white dark:bg-neutral-900">
      <Sidebar />
      <div className="absolute inset-y-0 left-64 w-px bg-black/[0.06] hidden md:block dark:bg-white/[0.06]" />
      <main className="relative flex min-h-0 flex-1 flex-col items-center overflow-hidden pb-16 md:pb-0">
        <OfflineBanner />
        <WakingBanner />
        <Topbar onTrip={onTrip} onMenu={onMenu} darkMode={darkMode} onToggleDark={onToggleDark} />
        <div className="w-full max-w-3xl px-4">
          <div className="h-px w-full bg-gradient-to-r from-transparent via-orange-200 to-transparent dark:via-orange-900/50" />
        </div>
        <ThreadView compact={false} />
      </main>
      <CanvasPanel />
    </div>
  );
}

/* ─── Trip Canvas: side panel on wide screens, bottom sheet otherwise ── */
function useIsWide() {
  const [wide, setWide] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const on = () => setWide(mq.matches);
    on();
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return wide;
}

function CanvasPanel() {
  const { canvasId, openCanvas } = useApp();
  const wide = useIsWide();
  if (!canvasId) return null;
  if (!wide) return <CanvasSheet />;
  return (
    <aside
      aria-label="Trip canvas"
      className="animate-fade-in flex w-[min(480px,42vw)] shrink-0 flex-col border-l border-black/[0.07] dark:border-white/[0.07]"
    >
      <TripCanvas onClose={() => openCanvas(null)} />
    </aside>
  );
}

function CanvasSheet({ contained = false }: { contained?: boolean }) {
  const { canvasId, openCanvas } = useApp();
  if (!canvasId) return null;
  const pos = contained ? "absolute" : "fixed";
  return (
    <div className={`${pos} inset-0 z-40`}>
      <div className={`${pos} inset-0 bg-black/40 backdrop-blur-[2px]`} onClick={() => openCanvas(null)} aria-hidden />
      <div
        role="dialog"
        aria-label="Trip canvas"
        className={`${pos} inset-x-0 bottom-0 flex h-[86%] flex-col overflow-hidden rounded-t-3xl shadow-2xl`}
        style={{ animation: "slideUp 0.28s ease-out both" }}
      >
        <div className="flex justify-center bg-white pt-2 dark:bg-neutral-900">
          <span className="h-1 w-10 rounded-full bg-neutral-300 dark:bg-white/20" />
        </div>
        <TripCanvas onClose={() => openCanvas(null)} />
      </div>
    </div>
  );
}

/* ─── Mini widget topbar ─────────────────────────────────────── */
function MiniTopbar({ onBubble, onFull }: { onBubble: () => void; onFull: () => void }) {
  return (
    <div className="flex items-center justify-between border-b border-black/[0.07] bg-white px-3.5 py-3 dark:bg-neutral-950 dark:border-white/[0.07]">
      <span className="flex items-center gap-2 font-display text-[14px] font-semibold text-neutral-900 dark:text-white">
        <LogoMark size="sm" />
        TripPilot
      </span>
      <span className="flex items-center gap-1.5">
        <button title="Collapse" aria-label="Collapse" onClick={onBubble}
          className="flex h-7 w-7 items-center justify-center rounded-lg text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-white/10">−</button>
        <button title="Expand" aria-label="Expand" onClick={onFull}
          className="flex h-7 w-7 items-center justify-center rounded-lg text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-white/10">⛶</button>
      </span>
    </div>
  );
}

/* ─── Shell ──────────────────────────────────────────────────── */
function Shell() {
  const { mode, setMode, setTheme, canvasId, openCanvas } = useApp();
  const toggleTrips = () => { openCanvas(null); setShowTrip((v) => !v); };
  const [showTrip, setShowTrip] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [darkMode, setDarkMode] = useState(false);

  // Init dark mode from localStorage
  useEffect(() => {
    try {
      const saved = localStorage.getItem("trip-theme");
      const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      const isDark = saved ? saved === "dark" : prefersDark;
      setDarkMode(isDark);
      applyDark(isDark);
    } catch { /* noop */ }
  }, []);

  function applyDark(dark: boolean) {
    if (dark) {
      document.documentElement.classList.add("dark");
    } else {
      document.documentElement.classList.remove("dark");
    }
  }

  const toggleDark = () => {
    const next = !darkMode;
    setDarkMode(next);
    applyDark(next);
    try {
      localStorage.setItem("trip-theme", next ? "dark" : "light");
    } catch { /* noop */ }
    setTheme(next ? "dark" : "light");
  };

  // Esc closes the mobile drawer (the floating widget handles its own Esc/outside-click).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setDrawerOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="fixed inset-0 h-screen w-full overflow-hidden bg-white dark:bg-neutral-900">
      {/* ── Floating widget: bubble ↔ mini panel (assistant-ui AssistantModal) ── */}
      {mode !== "full" && (
        <AssistantModalPrimitive.Root
          open={mode === "mini"}
          onOpenChange={(open) => setMode(open ? "mini" : "bubble")}
        >
          <AssistantModalPrimitive.Anchor className="fixed bottom-6 right-6 h-14 w-14">
            <AssistantModalPrimitive.Trigger
              title={mode === "mini" ? "Close TripPilot" : "Chat with TripPilot"}
              aria-label={mode === "mini" ? "Close TripPilot chat" : "Open TripPilot chat"}
              className="group relative h-14 w-14"
            >
              <span className="absolute inset-0 rounded-full bg-orange-400/20 transition-all duration-500 group-hover:scale-125 group-hover:opacity-0" />
              <span className="relative flex h-14 w-14 items-center justify-center rounded-full bg-gradient-to-br from-neutral-900 to-neutral-700 text-xl text-orange-400 shadow-xl shadow-black/25 transition-transform duration-200 group-hover:scale-105">
                {mode === "mini" ? <X className="h-5 w-5" /> : "✈"}
              </span>
            </AssistantModalPrimitive.Trigger>
          </AssistantModalPrimitive.Anchor>
          <AssistantModalPrimitive.Content
            side="top"
            align="end"
            sideOffset={14}
            className="z-50 flex h-[min(74vh,720px)] w-[min(94vw,500px)] min-w-[340px] flex-col overflow-hidden rounded-2xl border border-black/[0.09] bg-white shadow-2xl data-[state=open]:animate-msg-in dark:border-white/[0.09] dark:bg-neutral-950"
            style={{ boxShadow: "0 24px 60px rgba(0,0,0,0.18), 0 0 0 1px rgba(0,0,0,0.06)" }}
          >
            <MiniTopbar onBubble={() => setMode("bubble")} onFull={() => setMode("full")} />
            <div className="relative flex min-h-0 flex-1 flex-col items-center overflow-hidden">
              <ThreadView compact />
              <CanvasSheet contained />
            </div>
          </AssistantModalPrimitive.Content>
        </AssistantModalPrimitive.Root>
      )}

      {/* ── Full view ── */}
      {mode === "full" && (
        <div className="absolute inset-0">
          <MobileDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} />
          <FullView
            onTrip={toggleTrips}
            onMenu={() => setDrawerOpen(true)}
            darkMode={darkMode}
            onToggleDark={toggleDark}
          />
          <BottomNav
            onMenu={() => setDrawerOpen(true)}
            onTrip={toggleTrips}
            darkMode={darkMode}
            onToggleDark={toggleDark}
          />
          {showTrip && !canvasId && (
            <div className="absolute bottom-3 right-3 top-3 z-20 hidden w-80 overflow-y-auto lg:block">
              <TripPanel />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <ChatProvider>
      <Shell />
    </ChatProvider>
  );
}
