"use client";

import React, { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import {
  AssistantRuntimeProvider,
  useExternalStoreRuntime,
  WebSpeechDictationAdapter,
  WebSpeechSynthesisAdapter,
  type AppendMessage,
  type AttachmentAdapter,
  type CompleteAttachment,
  type ExternalThreadQueueAdapter,
  type FeedbackAdapter,
  type PendingAttachment,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { API, apiDelete, apiUrl, demoHeaders, apiGet, apiPatch, apiPost, uploadImage } from "@/lib/api";
import type { ChatMode, ProvidersData, SSEEvent, ThreadRow } from "@/lib/types";
import { activityReducer, emptyActivity, type ActivityState } from "@/lib/activity-reducer";
import { activityToParts } from "@/lib/parts";
import { replayTurn, splitQuote } from "@/lib/replay";
import { buildCanvas } from "@/lib/canvas";

export type Mode = "bubble" | "mini" | "full";

/** Our store keeps plain text per message; activity steps are merged in for assistant-ui. */
interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  attachments?: CompleteAttachment[];
  /** Text the user quoted from an earlier answer (SelectionToolbar → Quote). */
  quote?: { text: string; messageId: string };
  /** Transport failure — shown via MessagePrimitive.Error with a retry. */
  error?: string;
}

/** /api/threads/{id}/history row: recorded turns carry their SSE events. */
interface HistoryItem {
  id?: string;
  role: string;
  content: string;
  events?: SSEEvent[];
  meta?: { files?: { id: string; name?: string }[]; [k: string]: unknown };
}

interface QueuedMessage {
  id: string;
  text: string;
  attachments: CompleteAttachment[];
  quote?: StoredMessage["quote"];
}

interface AppCtxValue {
  send: (text: string) => void;
  reload: () => void;
  stop: () => void;
  resume: (decisions: Record<string, unknown>[]) => Promise<void>;
  /** Answer a plan-mode plan: approve, edit (with new text) or reject (with a reason). */
  resumePlan: (d: { type: "approve" | "edit" | "reject"; plan?: string; message?: string }) => Promise<void>;
  /** Edit one of your messages: a new branch from just before it, then the new text is sent. */
  editMessage: (userMessageId: string, text: string) => Promise<string | null>;
  /** Branch points in the open chat: at your message number `turn`, switch between `options`. */
  branches: Record<number, { options: { thread_id: string; title: string }[]; current: number }>;
  /** 0-based position of a user message among the user messages (for the branch picker). */
  userIndex: (messageId: string) => number;
  /** Rewind the chat to just after this answer, or fork it into a new chat from there. */
  branchAt: (assistantId: string, kind: "rewind" | "fork") => Promise<string | null>;
  /** Permission mode for the open chat: default | accept-writes | plan | autonomous. */
  chatMode: ChatMode;
  setChatMode: (m: ChatMode) => void;
  /** False when an admin turned autonomous mode off (settings.json). */
  autonomousAllowed: boolean;
  newChat: () => void;
  openThread: (id: string) => void;
  deleteThread: (id: string) => void;
  renameThread: (id: string, title: string) => void;
  /** Trip Canvas: which assistant turn's plan is open in the side panel / sheet. */
  canvasId: string | null;
  openCanvas: (id: string | null) => void;
  messageTexts: Record<string, string>;
  /** Follow-ups sent while a run is going; they go out in order once it ends. */
  queued: QueuedMessage[];
  unqueue: (id: string) => void;
  /** Add a queued message to the answer being written (instead of waiting for it). */
  steerNow: (id: string) => Promise<void>;
  refreshThreads: () => void;
  setModelSel: (s: string) => void;
  setMode: (m: Mode) => void;
  mode: Mode;
  modelSel: string;
  providers: ProvidersData | null;
  threads: ThreadRow[];
  activeThread: string;
  activities: Record<string, ActivityState>;
  artifacts: Record<string, { kind: string; url: string; name: string }[]>;
  trips: Record<string, { trip_id: string; title: string }[]>;
  langfuseUrls: Record<string, string>;
  modelUsed: Record<string, string>;
  isRunning: boolean;
  isEmpty: boolean;
  theme: "light" | "dark";
  setTheme: (t: "light" | "dark") => void;
}

export const AppCtx = createContext<AppCtxValue>({} as AppCtxValue);
export const useApp = () => useContext(AppCtx);

function appendText(m: AppendMessage): string {
  return m.content.map((p) => (p.type === "text" ? p.text : "")).join("");
}

const fileUrl = (id: string) => apiUrl(`/api/files/${id}`);

/** Uploads on add (so the composer thumbnail is the real stored file); backend file_id is the attachment id. */
const imageAttachments: AttachmentAdapter = {
  accept: "image/*",
  async add({ file }): Promise<PendingAttachment> {
    if (file.size > 8 * 1024 * 1024) throw new Error("Images must be 8 MB or smaller.");
    const up = await uploadImage(file);
    return {
      id: up.file_id, type: "image", name: up.name, contentType: file.type, file,
      status: { type: "requires-action", reason: "composer-send" },
    };
  },
  async remove() { /* stored uploads expire server-side */ },
  async send(a): Promise<CompleteAttachment> {
    return { ...a, status: { type: "complete" }, content: [{ type: "image", image: fileUrl(a.id) }] };
  },
};

async function parseSSE(
  res: Response,
  onEvent: (d: Record<string, unknown>) => void
): Promise<void> {
  const reader = res.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const parts = buf.split("\n\n");
    buf = parts.pop() || "";
    for (const line of parts) {
      if (!line.startsWith("data: ")) continue;
      try {
        onEvent(JSON.parse(line.slice(6)));
      } catch {
        /* partial */
      }
    }
  }
}

export function ChatProvider({ children }: { children: React.ReactNode }) {
  const [messages, setMessages] = useState<StoredMessage[]>([]);
  const [isRunning, setIsRunning] = useState(false);
  const [threads, setThreads] = useState<ThreadRow[]>([]);
  const [activeThread, setActiveThread] = useState(() => {
    // Same chat across reloads: forgotten-thread feeling ka main fix.
    try {
      const saved = localStorage.getItem("trip-thread");
      if (saved) return saved;
    } catch { /* noop */ }
    return "t_" + Math.random().toString(36).slice(2, 8);
  });
  const [sugg, setSugg] = useState<string[]>([]);
  const [activities, setActivities] = useState<Record<string, ActivityState>>({});
  const [artifacts, setArtifacts] = useState<Record<string, { kind: string; url: string; name: string }[]>>({});
  const [trips, setTrips] = useState<Record<string, { trip_id: string; title: string }[]>>({});
  const [langfuseUrls, setLangfuseUrls] = useState<Record<string, string>>({});
  const [modelUsed, setModelUsed] = useState<Record<string, string>>({});
  const [providers, setProviders] = useState<ProvidersData | null>(null);
  const setQueuedRef = useRef<React.Dispatch<React.SetStateAction<QueuedMessage[]>>>(() => {});
  const [modelSel, setModelSelState] = useState(
    () => (typeof window !== "undefined" && localStorage.getItem("trip-model")) || "gemini||gemini-3.5-flash-lite"
  );
  const [mode, setMode] = useState<Mode>("bubble");
  const [canvasId, setCanvasId] = useState<string | null>(null);
  const [theme, setThemeState] = useState<"light" | "dark">("light");

  const modelSelRef = useRef(modelSel);
  const threadRef = useRef(activeThread);
  threadRef.current = activeThread;
  const abortRef = useRef<AbortController | null>(null);
  const traceIdsRef = useRef<Record<string, string>>({});

  const setTheme = useCallback((t: "light" | "dark") => {
    setThemeState(t);
    try {
      document.documentElement.dataset.theme = t;
      localStorage.setItem("trip-theme", t);
    } catch { /* noop */ }
  }, []);

  React.useEffect(() => {
    try {
      const saved = localStorage.getItem("trip-theme");
      if (saved === "dark" || saved === "light") {
        setThemeState(saved);
        document.documentElement.dataset.theme = saved;
      }
    } catch { /* noop */ }
  }, []);

  const setModelSel = useCallback((s: string) => {
    modelSelRef.current = s;
    setModelSelState(s);
    try {
      localStorage.setItem("trip-model", s);
    } catch { /* noop */ }
  }, []);

  const refreshProviders = useCallback(async () => {
    try {
      const d = await apiGet<ProvidersData>("/api/providers");
      setProviders(d);
      if (!localStorage.getItem("trip-model")) setModelSel(`${d.default.provider}||${d.default.model}`);
    } catch { /* offline */ }
  }, [setModelSel]);

  React.useEffect(() => {
    refreshProviders();
  }, [refreshProviders]);

  const refreshThreads = useCallback(async () => {
    try {
      const r = await apiGet<ThreadRow[]>("/api/threads");
      setThreads(r);
    } catch { /* offline */ }
  }, []);

  React.useEffect(() => {
    refreshThreads();
  }, [refreshThreads]);

  const applyEvent = useCallback((aid: string, raw: SSEEvent) => {
    const d: SSEEvent = { ...raw, _ts: Date.now() }; // client clock for tool timings
    const t = d.type as string;
    if (t === "agent_start") {
      const prov = String(d.llm_provider ?? "");
      const mod = String(d.llm_model ?? "");
      if (prov || mod) setModelUsed((p) => ({ ...p, [aid]: `${prov}/${mod}` }));
    }
    if (t === "guardrail" && typeof d.masked_message === "string") {
      // Show the user's message the way the server stored it (card numbers etc. removed).
      const masked = d.masked_message;
      setMessages((prev) => {
        const i = prev.findIndex((m) => m.id === aid);
        const u = i > 0 ? prev[i - 1] : undefined;
        if (!u || u.role !== "user" || u.quote) return prev;
        return prev.map((m, j) => (j === i - 1 ? { ...m, text: masked } : m));
      });
    }
    if (t === "suggestions") {
      setSugg((Array.isArray(d.items) ? d.items : []) as string[]);
      return;
    }
    if (t === "steer_returned" && Array.isArray(d.texts)) {  // the run ended first: send them next
      const back = (d.texts as unknown[]).map((x, i) => ({ id: `q${Date.now()}r${i}`, text: String(x), attachments: [] }));
      setQueuedRef.current((q) => [...back, ...q]);
      return;
    }
    if (t === "model_switch" && d.provider && d.model) {  // /model provider/model
      setModelSel(`${String(d.provider)}||${String(d.model)}`);
      return;
    }
    if (t === "artifact") {
      const a = { kind: String(d.kind ?? ""), url: String(d.url ?? ""), name: String(d.name ?? "") };
      if (a.url) setArtifacts((p) => ({ ...p, [aid]: [...(p[aid] || []), a] }));
      return;
    }
    if (t === "trip_update") {
      const tr = { trip_id: String(d.trip_id ?? ""), title: String(d.title ?? "") };
      if (tr.trip_id) setTrips((p) => ({ ...p, [aid]: [...(p[aid] || []).filter((x) => x.trip_id !== tr.trip_id), tr] }));
      return;
    }
    if (t === "done" && typeof d.langfuse_url === "string" && d.langfuse_url) {
      setLangfuseUrls((p) => ({ ...p, [aid]: d.langfuse_url as string }));
    }
    if (t === "done" && typeof d.trace_id === "string" && d.trace_id) {
      traceIdsRef.current[aid] = d.trace_id;
    }
    setActivities((p) => ({ ...p, [aid]: activityReducer(p[aid] || emptyActivity(), d) }));
  }, []);

  const newChat = useCallback(() => {
    abortRef.current?.abort();
    const id = "t_" + Math.random().toString(36).slice(2, 8);
    threadRef.current = id;
    setActiveThread(id);
    try { localStorage.setItem("trip-thread", id); } catch { /* noop */ }
    setMessages([]);
    setSugg([]);
    setCanvasId(null);
  }, []);

  const openThread = useCallback(async (id: string) => {
    abortRef.current?.abort();
    try {
      const h = await apiGet<HistoryItem[]>(`/api/threads/${id}/history`);
      const msgs: StoredMessage[] = [];
      const acts: Record<string, ActivityState> = {};
      const models: Record<string, string> = {};
      const lf: Record<string, string> = {};
      const arts: Record<string, { kind: string; url: string; name: string }[]> = {};
      const trs: Record<string, { trip_id: string; title: string }[]> = {};
      h.forEach((m, i) => {
        const mid = m.id || `${id}-${i}`;
        if (m.role === "user") {
          const { text, quote } = splitQuote(m.content);
          const files = (m.meta?.files ?? []) as { id: string; name?: string }[];
          msgs.push({
            id: mid, role: "user", text,
            quote: quote ? { text: quote, messageId: "" } : undefined,
            attachments: files.map((f) => ({
              id: f.id, type: "image" as const, name: f.name || f.id, contentType: "image/*",
              status: { type: "complete" as const }, content: [{ type: "image" as const, image: fileUrl(f.id) }],
            })),
          });
          return;
        }
        msgs.push({ id: mid, role: "assistant", text: m.content });
        if (m.events?.length) {
          const r = replayTurn(m.events);
          if (r.activity.steps.length || r.activity.question || r.activity.plan || r.activity.notices?.length) acts[mid] = r.activity;
          if (r.model) models[mid] = r.model;
          if (r.langfuseUrl) lf[mid] = r.langfuseUrl;
          if (r.traceId) traceIdsRef.current[mid] = r.traceId;
          if (r.artifacts.length) arts[mid] = r.artifacts;
          if (r.trips.length) trs[mid] = r.trips;
        }
      });
      setMessages(msgs);
      setCanvasId(null);
      setActivities((p) => ({ ...p, ...acts }));
      setModelUsed((p) => ({ ...p, ...models }));
      setLangfuseUrls((p) => ({ ...p, ...lf }));
      setArtifacts((p) => ({ ...p, ...arts }));
      setTrips((p) => ({ ...p, ...trs }));
      // Follow-up chips for the last answer were saved with the turn.
      const lastAsst = [...h].reverse().find((m) => m.role === "assistant");
      const saved = lastAsst?.meta?.suggestions;
      setSugg(Array.isArray(saved) ? saved.map(String).slice(0, 3) : []);
      threadRef.current = id;
      setActiveThread(id);
      try { localStorage.setItem("trip-thread", id); } catch { /* noop */ }
    } catch { /* offline */ }
  }, []);

  const deleteThread = useCallback(async (id: string) => {
    try { await apiDelete(`/api/threads/${id}`); } catch { /* offline */ }
    if (id === threadRef.current) newChat();
    refreshThreads();
  }, [newChat, refreshThreads]);

  const patchThread = useCallback(async (id: string, body: { title?: string; archived?: boolean; mode?: string }) => {
    try { await apiPatch(`/api/threads/${id}`, body); } catch { /* offline */ }
    refreshThreads();
  }, [refreshThreads]);

  const renameThread = useCallback((id: string, title: string) => {
    if (title.trim()) patchThread(id, { title: title.trim() });
  }, [patchThread]);

  // First load: restore saved thread's messages, or auto-open the most
  // recent chat instead of a blank (forgetful-looking) screen.
  React.useEffect(() => {
    (async () => {
      try {
        const saved = localStorage.getItem("trip-thread");
        if (saved) { await openThread(saved); return; }
        const rows = await apiGet<ThreadRow[]>("/api/threads");
        if (rows.length) await openThread(rows[0].thread_id);
      } catch { /* offline */ }
    })();
  }, [openThread]);

  const streamInto = useCallback(async (aid: string, url: string, body: Record<string, unknown>) => {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setIsRunning(true);
    try {
      setMessages((prev) => prev.map((m) => (m.id === aid && m.error ? { ...m, error: undefined } : m)));
      const res = await fetch(`${API}${url}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-PAM-Token": process.env.NEXT_PUBLIC_PAM_TOKEN || "", ...demoHeaders() },
        body: JSON.stringify(body),
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      let full = "";
      await parseSSE(res, (d) => {
        const type = (d as Record<string, unknown>).type;
        // Follow-up chips arrive after `done`; drop them if a newer run already started.
        if (type === "suggestions" && abortRef.current !== ctrl) return;
        applyEvent(aid, d as SSEEvent);
        // The answer is final at `done` — free the composer (chips may still stream in).
        if (type === "done" && abortRef.current === ctrl) {
          setIsRunning(false);
          refreshThreads();
        }
        if ((d as Record<string, unknown>).type === "text_delta") {
          full += String((d as Record<string, unknown>).content ?? "");
          const snapshot = full;
          setMessages((prev) => prev.map((m) => (m.id === aid ? { ...m, text: snapshot } : m)));
        }
      });
    } catch {
      if (!ctrl.signal.aborted)
        setMessages((prev) => prev.map((m) =>
          m.id === aid ? { ...m, error: "Couldn't reach TripPilot — is the backend running on :8101?" } : m));
    } finally {
      if (abortRef.current === ctrl) setIsRunning(false);
      refreshThreads();
    }
  }, [applyEvent, refreshThreads]);

  const runQuery = useCallback(async (
    query: string, attachments: CompleteAttachment[] = [], quote?: StoredMessage["quote"],
  ) => {
    const uid = `u${Date.now()}`;
    const aid = `a${Date.now()}`;
    if (/^\s*\/mode\b/.test(query)) {  // the server decides; take its value from the thread list
      const tid = threadRef.current;
      setChatModes((p) => { const { [tid]: _drop, ...rest } = p; return rest; });
    }
    setMessages((prev) => [
      ...prev,
      { id: uid, role: "user", text: query, attachments, quote },
      { id: aid, role: "assistant", text: "" },
    ]);
    // The agent sees the quoted passage as context for the follow-up.
    const message = quote ? `> ${quote.text.replace(/\n/g, "\n> ")}\n\n${query}` : query;
    setSugg([]);
    const [prov, mod] = (modelSelRef.current || "||").split("||");
    await streamInto(aid, "/api/chat", {
      message, thread_id: threadRef.current,
      provider: prov || undefined, model: mod || undefined,
      files: attachments.map((a) => a.id),
    });
  }, [streamInto]);

  const send = useCallback((text: string) => {
    if (runningRef.current) setQueued((q) => [...q, { id: `q${Date.now()}`, text, attachments: [] }]);
    else runQuery(text);
  }, [runQuery]);

  const reload = useCallback(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const m = messages[i];
      if (m.role === "user" && m.text.trim()) {
        // Retry after a failure replaces the failed turn instead of repeating the question.
        if (messages[messages.length - 1]?.error) setMessages((prev) => prev.slice(0, i));
        runQuery(m.text.trim(), m.attachments, m.quote);
        return;
      }
    }
  }, [messages, runQuery]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  const resume = useCallback(async (decisions: Record<string, unknown>[]) => {
    const lastAid = (() => {
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i].role === "assistant") return messages[i].id;
      }
      return `a${Date.now()}`;
    })();
    const [prov, mod] = (modelSelRef.current || "||").split("||");
    await streamInto(lastAid, "/api/chat/resume", {
      thread_id: threadRef.current,
      provider: prov || undefined, model: mod || undefined, decisions,
    });
  }, [messages, streamInto]);

  const resumePlan = useCallback(async (d: { type: "approve" | "edit" | "reject"; plan?: string; message?: string }) => {
    const lastAid = (() => {
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i].role === "assistant") return messages[i].id;
      }
      return `a${Date.now()}`;
    })();
    // Approving leaves plan mode: the chat goes back to the default mode.
    if (d.type !== "reject") setChatModes((p) => ({ ...p, [threadRef.current]: defaultModeRef.current }));
    const [prov, mod] = (modelSelRef.current || "||").split("||");
    await streamInto(lastAid, "/api/chat/resume", {
      thread_id: threadRef.current,
      provider: prov || undefined, model: mod || undefined, plan: d,
    });
  }, [messages, streamInto]);

  const branchAt = useCallback(async (assistantId: string, kind: "rewind" | "fork") => {
    const i = messages.findIndex((m) => m.id === assistantId);
    if (i < 0) return null;
    // Keep every user message up to (and including) the one this answer replied to.
    const keep = messages.slice(0, i + 1).filter((m) => m.role === "user").length;
    const tid = threadRef.current;
    try {
      const r = await apiPost<{ ok: boolean; thread_id?: string; note?: string; error?: string }>(
        `/api/threads/${tid}/${kind}`, { keep_turns: keep });
      if (!r.ok) return r.error || "That didn't work.";
      await openThread(kind === "fork" && r.thread_id ? r.thread_id : tid);
      refreshThreads();
      return r.note || null;
    } catch {
      return "Couldn't reach TripPilot. Is the backend running?";
    }
  }, [messages, openThread, refreshThreads]);

  const editMessage = useCallback(async (userMessageId: string, text: string) => {
    const users = messages.filter((m) => m.role === "user");
    const keep = users.findIndex((m) => m.id === userMessageId);
    if (keep < 0 || !text.trim() || runningRef.current) return "Can't edit that message right now.";
    try {
      const r = await apiPost<{ ok: boolean; thread_id?: string; error?: string }>(
        `/api/threads/${threadRef.current}/fork`, { keep_turns: keep, edit: true });
      if (!r.ok || !r.thread_id) return r.error || "That didn't work.";
      await openThread(r.thread_id);
      refreshThreads();
      runQuery(text.trim());
      return null;
    } catch {
      return "Couldn't reach TripPilot. Is the backend running?";
    }
  }, [messages, openThread, refreshThreads, runQuery]);

  type BranchPoint = { turn: number; options: { thread_id: string; title: string }[]; current: number };
  const [branches, setBranches] = useState<Record<number, Omit<BranchPoint, "turn">>>({});
  React.useEffect(() => {
    if (!activeThread) return;
    let live = true;
    apiGet<{ branches: BranchPoint[] }>(`/api/threads/${activeThread}/branches`)
      .then((d) => { if (live) setBranches(Object.fromEntries(d.branches.map((b) => [b.turn, b]))); })
      .catch(() => { if (live) setBranches({}); });
    return () => { live = false; };
  }, [activeThread, threads]);
  const userIndex = useCallback(
    (id: string) => messages.filter((m) => m.role === "user").findIndex((m) => m.id === id), [messages]);

  // Mode per chat: server value from the thread list (a new chat: settings' defaultMode),
  // overridden right away when picked.
  const [chatModes, setChatModes] = useState<Record<string, ChatMode>>({});
  const [modeSettings, setModeSettings] = useState<{ defaultMode: ChatMode; autonomousAllowed: boolean }>(
    { defaultMode: "default", autonomousAllowed: true });
  const defaultModeRef = useRef<ChatMode>("default");
  defaultModeRef.current = modeSettings.defaultMode;
  React.useEffect(() => {
    apiGet<{ defaultMode: ChatMode; autonomousAllowed: boolean }>("/api/settings")
      .then((d) => setModeSettings({ defaultMode: d.defaultMode, autonomousAllowed: d.autonomousAllowed }))
      .catch(() => { /* offline: keep defaults */ });
  }, []);
  const chatMode: ChatMode = chatModes[activeThread]
    ?? (threads.find((t) => t.thread_id === activeThread)?.mode as ChatMode | undefined)
    ?? modeSettings.defaultMode;
  const setChatMode = useCallback((m: ChatMode) => {
    const id = threadRef.current;
    setChatModes((p) => ({ ...p, [id]: m }));
    patchThread(id, { mode: m });
  }, [patchThread]);
  const autonomousAllowed = modeSettings.autonomousAllowed;

  // Never run two turns into one thread at once: follow-ups wait their turn.
  const [queued, setQueued] = useState<QueuedMessage[]>([]);
  const runningRef = useRef(false);
  runningRef.current = isRunning;

  const onNew = useCallback(async (m: AppendMessage) => {
    const text = appendText(m).trim();
    const atts = (m.attachments ?? []) as CompleteAttachment[];
    const quote = (m.metadata?.custom as { quote?: StoredMessage["quote"] } | undefined)?.quote;
    if (!text && !atts.length) return;
    if (runningRef.current) {
      setQueued((q) => [...q, { id: `q${Date.now()}`, text, attachments: atts, quote }]);
      return;
    }
    await runQuery(text, atts, quote);
  }, [runQuery]);

  React.useEffect(() => {
    if (isRunning || queued.length === 0) return;
    const [next, ...rest] = queued;
    setQueued(rest);
    runQuery(next.text, next.attachments, next.quote);
  }, [isRunning, queued, runQuery]);

  const messageTexts = useMemo(
    () => Object.fromEntries(messages.filter((m) => m.role === "assistant").map((m) => [m.id, m.text])),
    [messages]
  );

  // Like Claude artifacts: a finished trip plan opens in the canvas on wide screens.
  const wasRunning = useRef(false);
  React.useEffect(() => {
    if (wasRunning.current && !isRunning && mode === "full" && window.innerWidth >= 1024) {
      const last = [...messages].reverse().find((m) => m.role === "assistant");
      if (last && buildCanvas(activities[last.id], last.text)?.tabs.includes("itinerary")) setCanvasId(last.id);
    }
    wasRunning.current = isRunning;
  }, [isRunning, messages, activities, mode]);

  const unqueue = useCallback((id: string) => setQueued((q) => q.filter((x) => x.id !== id)), []);
  setQueuedRef.current = setQueued;
  const steerNow = useCallback(async (id: string) => {
    const item = queued.find((x) => x.id === id);
    if (!item || !runningRef.current) return;
    try {
      const r = await apiPost<{ ok: boolean }>("/api/chat/steer", { thread_id: threadRef.current, text: item.text });
      if (r.ok) setQueued((q) => q.filter((x) => x.id !== id));
    } catch { /* not running any more: it stays queued and goes out next */ }
  }, [queued]);

  // assistant-ui only enables Send mid-run when a queue adapter exists; ours feeds `queued`.
  const toQueued = (m: AppendMessage): QueuedMessage => ({
    id: `q${Date.now()}${Math.random().toString(36).slice(2, 5)}`,
    text: appendText(m).trim(),
    attachments: (m.attachments ?? []) as CompleteAttachment[],
    quote: (m.metadata?.custom as { quote?: StoredMessage["quote"] } | undefined)?.quote,
  });
  const queueAdapter = useMemo<ExternalThreadQueueAdapter>(() => ({
    items: queued.map((q) => ({ id: q.id, prompt: q.text, parts: [{ type: "text" as const, text: q.text }] })),
    steerItems: [],
    enqueue: (m) => setQueued((q) => [...q, toQueued(m)]),
    steer: (m) => setQueued((q) => [toQueued(m), ...q]),
    move: () => { /* order is send order */ },
    edit: (id, m) => setQueued((q) => q.map((x) => (x.id === id ? { ...toQueued(m), id } : x))),
    remove: unqueue,
  }), [queued, unqueue]);

  // Assistant messages = activity steps (tool calls, reasoning) + answer text.
  const threadMessages = useMemo<ThreadMessageLike[]>(() => messages.map((m) =>
    m.role === "user"
      ? {
          id: m.id, role: "user", content: [{ type: "text", text: m.text }], attachments: m.attachments,
          ...(m.quote ? { metadata: { custom: { quote: m.quote } } } : {}),
        }
      : {
          id: m.id, role: "assistant", content: activityToParts(activities[m.id], m.text),
          ...(m.error ? { status: { type: "incomplete", reason: "error", error: m.error } as const } : {}),
        }
  ), [messages, activities]);

  const feedback = useMemo<FeedbackAdapter>(() => ({
    submit: ({ message, type }) => {
      fetch(`${API}/api/evals/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-PAM-Token": process.env.NEXT_PUBLIC_PAM_TOKEN || "", ...demoHeaders() },
        body: JSON.stringify({
          trace_id: traceIdsRef.current[message.id] || message.id,
          score: type === "positive" ? 5 : 1,
        }),
      }).catch(() => { /* offline */ });
    },
  }), []);

  const dictation = useMemo(
    () => (typeof window !== "undefined" && WebSpeechDictationAdapter.isSupported()
      ? new WebSpeechDictationAdapter({ language: navigator.language || "en-IN" })
      : undefined),
    []
  );

  const suggestions = useMemo(() => sugg.map((prompt) => ({ prompt })), [sugg]);

  const speech = useMemo(
    () => (typeof window !== "undefined" && "speechSynthesis" in window ? new WebSpeechSynthesisAdapter() : undefined),
    []
  );

  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    messages: threadMessages,
    isRunning,
    onNew,
    onCancel: async () => stop(),
    onReload: async () => reload(),
    convertMessage: (m) => m,
    suggestions,
    queue: queueAdapter,
    adapters: {
      attachments: imageAttachments,
      feedback,
      dictation,
      speech,
      threadList: {
        threadId: activeThread,
        threads: threads.filter((t) => !t.archived).map((t) => ({
          status: "regular" as const, id: t.thread_id, title: t.title || t.thread_id,
          custom: { trip: t.trip ?? null },
        })),
        archivedThreads: threads.filter((t) => t.archived).map((t) => ({
          status: "archived" as const, id: t.thread_id, title: t.title || t.thread_id,
          custom: { trip: t.trip ?? null },
        })),
        onSwitchToNewThread: newChat,
        onSwitchToThread: openThread,
        onDelete: deleteThread,
        onRename: renameThread,
        onArchive: (id) => {
          if (id === threadRef.current) newChat();
          return patchThread(id, { archived: true });
        },
        onUnarchive: (id) => patchThread(id, { archived: false }),
      },
    },
  });

  const value = useMemo(() => ({
    send, reload, stop, resume, resumePlan, chatMode, setChatMode, autonomousAllowed, branchAt,
    editMessage, branches, userIndex,
    newChat, openThread, deleteThread, renameThread, queued, unqueue, steerNow,
    canvasId, openCanvas: setCanvasId, messageTexts,
    refreshThreads, setModelSel, setMode,
    mode, modelSel, providers, threads, activeThread, activities, artifacts, trips, langfuseUrls,
    isRunning, theme, setTheme, modelUsed, isEmpty: messages.length === 0,
  }), [send, reload, stop, resume, resumePlan, chatMode, setChatMode, autonomousAllowed, branchAt,
      editMessage, branches, userIndex,
    editMessage, branches, userIndex,
      newChat, openThread, deleteThread, renameThread, queued, unqueue, steerNow,
      canvasId, messageTexts,
      refreshThreads, setModelSel,
      mode, modelSel, providers, threads, activeThread, activities, artifacts, trips, langfuseUrls,
      isRunning, theme, setTheme, modelUsed, messages.length]);

  return (
    <AppCtx.Provider value={value}>
      <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
    </AppCtx.Provider>
  );
}
