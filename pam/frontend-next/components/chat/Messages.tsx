"use client";

import React from "react";
import {
  ActionBarMorePrimitive,
  ActionBarPrimitive,
  AttachmentPrimitive,
  ChainOfThoughtPrimitive,
  ComposerPrimitive,
  ErrorPrimitive,
  MessagePrimitive,
  SelectionToolbarPrimitive,
  SuggestionPrimitive,
  ThreadPrimitive,
  useAui,
  useAuiState,
  useToolCallElapsed,
  type DataMessagePartComponent,
  type ReasoningMessagePartComponent,
  type SourceMessagePartComponent,
  type ToolCallMessagePartComponent,
  type TriggerAdapter,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import {
  AlertTriangle, ArrowUp, CalendarDays, Check, ChevronRight, Copy, Cpu, CornerDownRight, Download, ExternalLink, GitBranch, Mic, MoreHorizontal, Undo2,
  ChevronDown, ChevronLeft, Pencil, Plus, Quote, RotateCw, Save, ShieldCheck, Square, ThumbsDown, ThumbsUp, Volume2, VolumeX, X, Zap,
} from "lucide-react";
import { apiUrl, apiGet } from "@/lib/api";
import type { ChatMode, Step } from "@/lib/types";
import { useApp } from "./ChatContext";
import { Markdown, mdComponents, remarkPlugins } from "./markdown";
import { Home } from "./Home";
import { PlaceCarousel, PlaceIndexContext } from "./PlaceViews";
import { buildPlaceIndex, linkPlaces, mentionedPlaces } from "@/lib/places";
import { ActivityGroup } from "../activity/ActivityGroup";
import { TimelineStep } from "../activity/TimelineStep";
import { toolCards } from "../tools/ToolCards";
import { buildCanvas, CANVAS_TOOLS } from "@/lib/canvas";

function MarkdownText() {
  return (
    <MarkdownTextPrimitive
      smooth
      preprocess={linkPlaces}
      remarkPlugins={remarkPlugins}
      components={mdComponents}
      className="text-[15px] leading-[1.75] text-neutral-800 dark:text-neutral-100"
    />
  );
}

function AssistantText() {
  return <MarkdownText />;
}

/** Weather stays inline (quick glance); budget/places/route live in the Trip Canvas. */
const INLINE_TOO = new Set(["weather_forecast", "climate_typical"]);
/** ask_user: the agent's question with one-tap answers. Typing a reply works too. */
const AskCard: DataMessagePartComponent<Record<string, unknown>> = ({ data }) => {
  const { send, isRunning, messageTexts } = useApp();
  const msgId = useAuiState((s) => s.message.id);
  // Only the latest answer can still be answered.
  const ids = Object.keys(messageTexts);
  const latest = ids[ids.length - 1] === msgId;
  const options: string[] = (Array.isArray(data.options) ? (data.options as unknown[]) : []).map(String);
  return (
    <div className="rounded-2xl border border-black/[0.08] bg-white p-3.5 shadow-sm dark:border-white/10 dark:bg-neutral-900">
      <p className="text-[14px] font-medium text-neutral-800 dark:text-neutral-100">{String(data.question ?? "")}</p>
      {options.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {options.map((o: string) => (
            <button
              key={o}
              type="button"
              disabled={isRunning || !latest}
              onClick={() => send(o)}
              className="rounded-full border border-orange-200 bg-orange-50 px-3 py-1.5 text-[12.5px] font-medium text-orange-700 transition hover:bg-orange-100 disabled:cursor-default disabled:opacity-50 dark:border-orange-500/30 dark:bg-orange-500/10 dark:text-orange-200"
            >
              {o}
            </button>
          ))}
        </div>
      )}
      {latest && <p className="mt-2 text-[11.5px] text-neutral-500">Or type your own answer below.</p>}
    </div>
  );
};

/** Plan mode: the agent's plan, waiting for approve / edit / reject. */
const PlanCard: DataMessagePartComponent<Record<string, unknown>> = ({ data }) => {
  const { resumePlan, isRunning } = useApp();
  const status = String(data.status ?? "pending");
  const [editing, setEditing] = React.useState(false);
  const [text, setText] = React.useState(String(data.plan ?? ""));
  const [reason, setReason] = React.useState("");
  const pending = status === "pending";
  const label: Record<string, string> = { approve: "✓ Approved", edit: "✓ Approved with edits", reject: "✕ Sent back for changes" };
  const btn = "rounded-full px-4 py-2 text-xs font-semibold shadow-sm transition active:scale-95 disabled:opacity-50";
  return (
    <section aria-label="Plan for approval" className="overflow-hidden rounded-2xl border-2 border-sky-300 dark:border-sky-500/40">
      <div className="flex items-center gap-2 bg-sky-50 px-4 py-2.5 text-[13px] font-semibold text-sky-800 dark:bg-sky-500/10 dark:text-sky-200">
        <CalendarDays className="h-4 w-4" />
        {pending ? "Plan ready for your approval" : label[status] ?? "Plan"}
        {pending && <span className="ml-auto text-[11px] font-medium opacity-70">Nothing is saved, sent or booked until you approve</span>}
      </div>
      <div className="px-4 py-3">
        {editing ? (
          <textarea
            id="plan-edit"
            aria-label="Edit the plan"
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={10}
            className="w-full rounded-xl border border-neutral-200 bg-white p-2.5 font-mono text-[12px] text-neutral-800 outline-none focus:border-sky-300 dark:border-white/10 dark:bg-neutral-900 dark:text-neutral-100"
          />
        ) : (
          <div className="prose-sm max-w-none text-[13.5px] leading-relaxed text-neutral-800 dark:text-neutral-100">
            <Markdown text={String(data.plan ?? "")} />
          </div>
        )}
        {pending && (
          <div className="mt-3 space-y-2">
            <input
              id="plan-reject-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="What should change? (for Send back)"
              className="w-full rounded-xl border border-neutral-200 bg-white px-3 py-2 text-[12px] outline-none placeholder:text-neutral-400 focus:border-sky-300 dark:border-white/10 dark:bg-neutral-900"
            />
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={isRunning}
                onClick={() => (editing ? resumePlan({ type: "edit", plan: text }) : resumePlan({ type: "approve" }))}
                className={`${btn} bg-neutral-900 text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900`}>
                {editing ? "Approve edited plan" : "Approve plan"}
              </button>
              {!editing && (
                <button type="button" disabled={isRunning} onClick={() => setEditing(true)}
                  className={`${btn} border border-neutral-300 bg-white text-neutral-700 hover:border-neutral-500 dark:border-white/15 dark:bg-neutral-900 dark:text-neutral-200`}>
                  Edit
                </button>
              )}
              <button type="button" disabled={isRunning}
                onClick={() => resumePlan({ type: "reject", message: reason })}
                className={`${btn} border border-red-200 bg-white text-red-600 hover:bg-red-50 dark:border-red-500/30 dark:bg-neutral-900 dark:text-red-400`}>
                Send back
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
};

const MODES: { id: ChatMode; label: string; short: string; help: string }[] = [
  { id: "default", label: "Ask first", short: "Ask first",
    help: "Saving, exporting, emails, reminders and bookings each ask you first." },
  { id: "accept-writes", label: "Auto-save", short: "Auto-save",
    help: "Saving and exporting just happen. Emails, reminders and bookings still ask." },
  { id: "plan", label: "Plan first", short: "Plan mode",
    help: "Research only, then a plan for you to approve before anything happens." },
  { id: "autonomous", label: "Autonomous", short: "Autonomous",
    help: "Everything runs without asking, except what your admin locked. Bookings and emails go through." },
];

/** Composer picker: the chat's permission mode (what asks for approval). */
function ModePicker() {
  const { chatMode, setChatMode, autonomousAllowed, isRunning } = useApp();
  const [open, setOpen] = React.useState(false);
  // Open on the side with more room, and never past the window edge.
  const [place, setPlace] = React.useState<{ up: boolean; max: number }>({ up: true, max: 320 });
  const ref = React.useRef<HTMLDivElement>(null);
  const toggle = () => {
    const r = ref.current?.getBoundingClientRect();
    if (r && !open) {
      const above = r.top - 12, below = window.innerHeight - r.bottom - 12;
      setPlace({ up: above >= below, max: Math.max(120, Math.min(320, Math.max(above, below))) });
    }
    setOpen((o) => !o);
  };
  React.useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  const cur = MODES.find((m) => m.id === chatMode) ?? MODES[0];
  const Icon = chatMode === "plan" ? CalendarDays : chatMode === "autonomous" ? Zap : chatMode === "accept-writes" ? Save : ShieldCheck;
  const tone =
    chatMode === "plan" ? "bg-sky-100 text-sky-800 ring-1 ring-sky-300 dark:bg-sky-500/15 dark:text-sky-200 dark:ring-sky-500/40"
    : chatMode === "autonomous" ? "bg-amber-100 text-amber-900 ring-1 ring-amber-300 dark:bg-amber-500/15 dark:text-amber-200 dark:ring-amber-500/40"
    : "text-neutral-500 hover:bg-black/5 dark:text-neutral-400 dark:hover:bg-white/10";
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={isRunning}
        onClick={toggle}
        title={`Mode: ${cur.label}. ${cur.help}`}
        className={`flex h-9 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 text-[11.5px] font-semibold transition disabled:opacity-50 ${tone}`}
      >
        <Icon className="h-3.5 w-3.5" /> {cur.short}
        <ChevronDown className="h-3 w-3 opacity-60" />
      </button>
      {open && (
        <div role="menu" aria-label="Mode" style={{ maxHeight: place.max }}
          className={`absolute ${place.up ? "bottom-11" : "top-11"} left-0 z-30 w-72 max-w-[calc(100vw-2rem)] overflow-y-auto rounded-xl border border-black/10 bg-white p-1 shadow-lg dark:border-white/10 dark:bg-neutral-900`}>
          {MODES.map((m) => {
            const off = m.id === "autonomous" && !autonomousAllowed;
            return (
              <button key={m.id} type="button" role="menuitemradio" aria-checked={m.id === chatMode} disabled={off}
                onClick={() => { setChatMode(m.id); setOpen(false); }}
                className={`flex w-full flex-col items-start rounded-lg px-3 py-2 text-left transition disabled:cursor-not-allowed disabled:opacity-50 ${
                  m.id === chatMode ? "bg-black/5 dark:bg-white/10" : "hover:bg-black/5 dark:hover:bg-white/5"}`}>
                <span className="text-[13px] font-semibold text-neutral-900 dark:text-neutral-100">
                  {m.label}{m.id === chatMode ? " ✓" : ""}
                </span>
                <span className="text-[11.5px] leading-snug text-neutral-500 dark:text-neutral-400">
                  {off ? "Turned off by your admin." : m.help}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

const inlineCards = {
  ...(Object.fromEntries(
    Object.entries(toolCards).map(([k, C]) => [k, CANVAS_TOOLS.has(k) && !INLINE_TOO.has(k) ? () => null : C])
  ) as typeof toolCards),
  ask: AskCard,
  plan: PlanCard,
};

const useMessageText = () =>
  useAuiState((s) =>
    s.message.content.map((p) => (p.type === "text" ? p.text : "")).join("\n")
  );

/* ─── Activity: assistant-ui chain-of-thought group ──────────── */
/** One step row. The activity Step rides on the part's `artifact` (see lib/parts.ts). */
const ToolStep: ToolCallMessagePartComponent = ({ artifact, toolName, args, status }) => {
  const elapsedMs = useToolCallElapsed();
  const step = artifact as Step | undefined;
  if (step) return <TimelineStep step={step} elapsedMs={elapsedMs} />;
  return (
    <TimelineStep
      elapsedMs={elapsedMs}
      step={{ kind: "tool", id: toolName, tool: toolName, args,
              status: status.type === "running" ? "running" : "done" }}
    />
  );
};

const ReasoningStep: ReasoningMessagePartComponent = ({ text, status }) => (
  <TimelineStep step={{ kind: "thinking", id: "reasoning", text, status: status.type === "running" ? "running" : "done" }} />
);

function ActivityChain() {
  const id = useAuiState((s) => s.message.id);
  const { activities, modelUsed } = useApp();
  const act = activities[id];
  const [secs, setSecs] = React.useState(0);

  React.useEffect(() => {
    if (act?.done) return;
    const t = setInterval(() => setSecs((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [act?.done]);

  if (!act) return null;
  return (
    <ChainOfThoughtPrimitive.Root className="mb-3">
      <ActivityGroup activity={act} elapsed={secs} model={modelUsed[id]}>
        <ChainOfThoughtPrimitive.Parts
          components={{
            Reasoning: ReasoningStep,
            tools: { Fallback: ToolStep },
            Layout: ({ children }) => <div className="py-0.5">{children}</div>,
          }}
        />
      </ActivityGroup>
    </ChainOfThoughtPrimitive.Root>
  );
}

/* ─── Sources (assistant-ui source parts) ─────────────────────── */
function favicon(url: string) {
  try { return `https://www.google.com/s2/favicons?domain=${new URL(url).hostname}&sz=32`; }
  catch { return ""; }
}

const SourceChip: SourceMessagePartComponent = (p) => {
  if (p.sourceType !== "url") return null;
  let host = p.url;
  try { host = new URL(p.url).hostname.replace(/^www\./, ""); } catch { /* keep raw */ }
  return (
    <a
      href={p.url}
      target="_blank"
      rel="noreferrer"
      title={p.title || p.url}
      className="mr-1.5 mt-1.5 inline-flex max-w-[15rem] items-center gap-1.5 rounded-full border border-black/[0.08] bg-white py-1 pl-1.5 pr-2.5 align-top text-[11.5px] text-neutral-600 shadow-sm transition hover:border-orange-300 hover:text-orange-600 dark:border-white/10 dark:bg-neutral-900 dark:text-neutral-300"
    >
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={favicon(p.url)} alt="" className="h-3.5 w-3.5 shrink-0 rounded-sm" loading="lazy" />
      <span className="truncate">{p.title || host}</span>
    </a>
  );
};

/* ─── Message action bar (assistant-ui ActionBar + More menu) ── */
const actionBtn =
  "rounded-lg p-1.5 text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-600 dark:hover:bg-white/10 dark:hover:text-neutral-100";
const menuItem =
  "flex cursor-pointer select-none items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12.5px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100 dark:text-neutral-200 dark:data-[highlighted]:bg-white/10";

function AssistantActionBar() {
  const id = useAuiState((s) => s.message.id);
  const speaking = useAuiState((s) => s.message.speech !== undefined);
  const { langfuseUrls, modelUsed, branchAt, activeThread } = useApp();
  const url = langfuseUrls[id];
  const [branchNote, setBranchNote] = React.useState<string | null>(null);
  const branch = async (kind: "rewind" | "fork") => {
    if (kind === "rewind" && !window.confirm(
      "Remove everything after this answer? Saved trips, emails, reminders and bookings made later are not undone.")) return;
    setBranchNote(await branchAt(id, kind));
  };
  const model = modelUsed[id]?.split("/").pop();
  return (
    // Older answers show their actions on hover; the latest always does.
    <ActionBarPrimitive.Root hideWhenRunning autohide="not-last" className="flex items-center gap-0.5">
      <ActionBarPrimitive.Copy title="Copy answer" className={`group ${actionBtn}`}>
        <Copy className="h-3.5 w-3.5 group-data-[copied]:hidden" />
        <Check className="hidden h-3.5 w-3.5 text-emerald-500 group-data-[copied]:block" />
      </ActionBarPrimitive.Copy>
      <ActionBarPrimitive.Reload title="Regenerate" className={actionBtn}>
        <RotateCw className="h-3.5 w-3.5" />
      </ActionBarPrimitive.Reload>
      {speaking ? (
        <ActionBarPrimitive.StopSpeaking title="Stop reading" className={`${actionBtn} text-orange-500`}>
          <VolumeX className="h-3.5 w-3.5" />
        </ActionBarPrimitive.StopSpeaking>
      ) : (
        <ActionBarPrimitive.Speak title="Read aloud" className={actionBtn}>
          <Volume2 className="h-3.5 w-3.5" />
        </ActionBarPrimitive.Speak>
      )}
      <ActionBarPrimitive.FeedbackPositive title="Helpful" className={`${actionBtn} data-[submitted]:text-emerald-500`}>
        <ThumbsUp className="h-3.5 w-3.5" />
      </ActionBarPrimitive.FeedbackPositive>
      <ActionBarPrimitive.FeedbackNegative title="Not helpful" className={`${actionBtn} data-[submitted]:text-red-500`}>
        <ThumbsDown className="h-3.5 w-3.5" />
      </ActionBarPrimitive.FeedbackNegative>
      <ActionBarMorePrimitive.Root>
        <ActionBarMorePrimitive.Trigger title="More" className={actionBtn}>
          <MoreHorizontal className="h-3.5 w-3.5" />
        </ActionBarMorePrimitive.Trigger>
        <ActionBarMorePrimitive.Content
          align="start"
          sideOffset={6}
          className="z-50 min-w-[11rem] rounded-xl border border-black/[0.08] bg-white p-1 shadow-xl dark:border-white/10 dark:bg-neutral-900"
        >
          <ActionBarMorePrimitive.Item asChild className={menuItem}>
            <ActionBarPrimitive.ExportMarkdown filename="trippilot-plan.md">
              <Download className="h-3.5 w-3.5" /> Export as Markdown
            </ActionBarPrimitive.ExportMarkdown>
          </ActionBarMorePrimitive.Item>
          <ActionBarMorePrimitive.Item className={menuItem} onSelect={() => branch("fork")}>
            <GitBranch className="h-3.5 w-3.5" /> Fork chat from here
          </ActionBarMorePrimitive.Item>
          <ActionBarMorePrimitive.Item className={menuItem} onSelect={() => branch("rewind")}>
            <Undo2 className="h-3.5 w-3.5" /> Rewind to here
          </ActionBarMorePrimitive.Item>
          <ActionBarMorePrimitive.Item asChild className={menuItem}>
            <a href={apiUrl(`/api/threads/${activeThread}/export`)} download>
              <Download className="h-3.5 w-3.5" /> Export whole chat
            </a>
          </ActionBarMorePrimitive.Item>
          {model && (
            <ActionBarMorePrimitive.Item disabled className={`${menuItem} cursor-default opacity-70`}>
              <Cpu className="h-3.5 w-3.5" /> <span className="font-mono text-[11.5px]">{model}</span>
            </ActionBarMorePrimitive.Item>
          )}
          {url && (
            <ActionBarMorePrimitive.Item asChild className={menuItem}>
              <a href={url} target="_blank" rel="noreferrer">
                <ExternalLink className="h-3.5 w-3.5" /> View trace in Langfuse
              </a>
            </ActionBarMorePrimitive.Item>
          )}
        </ActionBarMorePrimitive.Content>
      </ActionBarMorePrimitive.Root>
      {branchNote && (
        <span role="status" className="ml-2 text-[11.5px] text-neutral-500 dark:text-neutral-400">{branchNote}</span>
      )}
    </ActionBarPrimitive.Root>
  );
}

/* ─── User message ──────────────────────────────────────────── */
function MessageImage() {
  const att = useAuiState((s) => s.attachment);
  const src = att.content?.find((c) => c.type === "image");
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src && "image" in src ? src.image : apiUrl(`/api/files/${att.id}`)}
      alt={att.name}
      className="max-h-40 rounded-2xl border border-black/10 object-cover shadow-sm dark:border-white/10"
    />
  );
}

function PamUserMessage() {
  const { editMessage, branches, userIndex, openThread, isRunning } = useApp();
  const id = useAuiState((s) => s.message.id);
  const text = useAuiState((s) => s.message.content.map((p) => (p.type === "text" ? p.text : "")).join(""));
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState("");
  const [err, setErr] = React.useState("");
  const point = branches[userIndex(id)];
  const save = async () => {
    if (!draft.trim()) return;
    const e = await editMessage(id, draft);
    if (e) setErr(e);
    else setEditing(false);
  };
  return (
    <MessagePrimitive.Root className="animate-msg-in ml-auto max-w-[78%] space-y-2">
      <MessagePrimitive.Quote>
        {({ text }) => (
          <div className="ml-auto flex max-w-full items-start gap-1.5 rounded-xl border-l-2 border-orange-300 bg-orange-50/60 px-3 py-1.5 text-[12px] italic text-neutral-500 dark:bg-orange-500/10 dark:text-neutral-400">
            <CornerDownRight className="mt-0.5 h-3 w-3 shrink-0" />
            <span className="line-clamp-2">{text}</span>
          </div>
        )}
      </MessagePrimitive.Quote>
      <div className="flex flex-wrap justify-end gap-2 empty:hidden">
        <MessagePrimitive.Attachments components={{ Attachment: MessageImage }} />
      </div>
      {editing ? (
        <div className="rounded-3xl rounded-br-lg bg-neutral-100 p-3 shadow-sm dark:bg-white/10">
          <textarea
            autoFocus
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
              if (e.key === "Escape") setEditing(false);
            }}
            aria-label="Edit your message"
            rows={Math.min(8, Math.max(2, draft.split("\n").length))}
            className="w-full min-w-[16rem] resize-none bg-transparent text-[15px] text-neutral-900 outline-none dark:text-neutral-50"
          />
          <div className="mt-2 flex items-center justify-end gap-2">
            {err && <span className="mr-auto text-[11.5px] text-red-500">{err}</span>}
            <button type="button" onClick={() => setEditing(false)}
              className="rounded-full px-3 py-1 text-[12px] font-semibold text-neutral-500 hover:bg-black/5 dark:hover:bg-white/10">Cancel</button>
            <button type="button" onClick={save} disabled={!draft.trim()}
              className="rounded-full bg-orange-500 px-3 py-1 text-[12px] font-semibold text-white hover:bg-orange-600 disabled:opacity-50">Send</button>
          </div>
        </div>
      ) : (
        <div className="rounded-3xl rounded-br-lg bg-neutral-100 px-4 py-3 text-neutral-900 shadow-sm dark:bg-white/10 dark:text-neutral-50">
          <MessagePrimitive.Parts components={{ Text: MarkdownText }} />
        </div>
      )}
      {!editing && (
        <div className="flex items-center justify-end gap-1 text-neutral-400">
          {point && point.options.length > 1 && (
            <div className="flex items-center gap-0.5 text-[11.5px] tabular-nums" aria-label="Versions of this message">
              <button type="button" disabled={point.current === 0 || isRunning} aria-label="Previous version"
                onClick={() => openThread(point.options[point.current - 1].thread_id)}
                className="rounded p-0.5 hover:text-neutral-700 disabled:opacity-30 dark:hover:text-neutral-200">
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
              {point.current + 1}/{point.options.length}
              <button type="button" disabled={point.current >= point.options.length - 1 || isRunning} aria-label="Next version"
                onClick={() => openThread(point.options[point.current + 1].thread_id)}
                className="rounded p-0.5 hover:text-neutral-700 disabled:opacity-30 dark:hover:text-neutral-200">
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          )}
          <button type="button" disabled={isRunning} onClick={() => { setDraft(text); setErr(""); setEditing(true); }}
            title="Edit: starts a new version from here (the original stays)" aria-label="Edit message"
            className="rounded p-1 opacity-60 transition hover:text-neutral-700 hover:opacity-100 disabled:opacity-30 dark:hover:text-neutral-200">
            <Pencil className="h-3.5 w-3.5" />
          </button>
        </div>
      )}
    </MessagePrimitive.Root>
  );
}

/* ─── Loading skeleton ──────────────────────────────────────── */
function AnswerSkeleton() {
  const [elapsed, setElapsed] = React.useState(0);
  React.useEffect(() => {
    const t = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="space-y-2.5 py-1" aria-live="polite" aria-label="TripPilot is thinking">
      <div className="flex items-center gap-2 text-[12.5px] font-medium text-neutral-500 dark:text-neutral-400">
        <span className="typing-dot h-1.5 w-1.5 rounded-full bg-orange-400" />
        {elapsed > 2 ? `Thinking · ${elapsed}s` : "Thinking…"}
      </div>
      {[92, 78, 60].map((w) => (
        <div key={w} className="skeleton h-3 rounded-full" style={{ width: `${w}%` }} />
      ))}
    </div>
  );
}

/* ─── Error (assistant-ui MessagePrimitive.Error) ────────────── */
function AnswerError() {
  const { reload } = useApp();
  return (
    <MessagePrimitive.Error>
      <ErrorPrimitive.Root className="flex items-start gap-2.5 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-[13px] text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="min-w-0 flex-1">
          <ErrorPrimitive.Message />
        </div>
        <button
          onClick={reload}
          className="shrink-0 rounded-full border border-red-200 bg-white px-3 py-1 text-[12px] font-semibold text-red-600 transition hover:bg-red-100 dark:border-red-500/30 dark:bg-transparent dark:text-red-300 dark:hover:bg-red-500/20"
        >
          Retry
        </button>
      </ErrorPrimitive.Root>
    </MessagePrimitive.Error>
  );
}

/* ─── Trip Canvas chip (opens the plan beside the chat) ──────── */
function CanvasChip({ id, text }: { id: string; text: string }) {
  const { activities, canvasId, openCanvas } = useApp();
  const model = React.useMemo(() => buildCanvas(activities[id], text), [activities, id, text]);
  if (!model) return null;
  const open = canvasId === id;
  const labels: Record<string, string> = { itinerary: "Itinerary", weather: "Weather", budget: "Budget", map: "Map" };
  return (
    <button
      onClick={() => openCanvas(open ? null : id)}
      aria-pressed={open}
      className={`group flex w-full max-w-md items-center gap-3 rounded-2xl border bg-white p-3 text-left shadow-sm transition hover:-translate-y-0.5 hover:shadow-md dark:bg-neutral-900 ${
        open ? "border-orange-400 ring-4 ring-orange-100 dark:ring-orange-500/20" : "border-black/[0.08] hover:border-orange-300 dark:border-white/10"
      }`}
    >
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-orange-400 to-orange-600 text-white shadow-sm">
        <CalendarDays className="h-5 w-5" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13.5px] font-semibold text-neutral-900 dark:text-neutral-50">{model.title}</span>
        <span className="block truncate text-[11.5px] text-neutral-500 dark:text-neutral-400">
          {model.tabs.map((t) => labels[t]).join(" · ")}
        </span>
      </span>
      <span className="flex shrink-0 items-center gap-0.5 text-[12px] font-semibold text-orange-600 dark:text-orange-400">
        {open ? "Open" : "View"} <ChevronRight className="h-3.5 w-3.5 transition group-hover:translate-x-0.5" />
      </span>
    </button>
  );
}

/* ─── Assistant message ─────────────────────────────────────── */
function PamAssistantMessage() {
  const id = useAuiState((s) => s.message.id);
  const isEmptyMsg = useAuiState((s) => s.message.content.length === 0);
  const running = useAuiState((s) => s.message.status?.type === "running");
  const failed = useAuiState((s) => s.message.status?.type === "incomplete");
  const text = useMessageText();
  const { activities } = useApp();
  const placeIndex = React.useMemo(() => buildPlaceIndex(activities[id]), [activities, id]);
  const mentioned = React.useMemo(() => (running ? [] : mentionedPlaces(text, placeIndex)), [running, text, placeIndex]);

  return (
    <PlaceIndexContext.Provider value={placeIndex}>
    <MessagePrimitive.Root className="animate-msg-in group/msg space-y-3">
      {isEmptyMsg && running ? (
        <AnswerSkeleton />
      ) : (
        <div className="space-y-3">
          <MessagePrimitive.Parts
            components={{
              Text: AssistantText,
              ChainOfThought: ActivityChain,
              Source: SourceChip,
              data: { by_name: inlineCards },
            }}
          />
        </div>
      )}

      <PlaceCarousel places={mentioned} />

      {!running && text.trim() && <CanvasChip id={id} text={text} />}

      <AnswerError />

      {/* Fixed-height slot so hover-revealed actions don't shift the layout */}
      <div className="h-7">{text.trim() && !failed && <AssistantActionBar />}</div>
    </MessagePrimitive.Root>
    </PlaceIndexContext.Provider>
  );
}

/* ─── Select text in an answer → quote it in a follow-up ──────── */
function QuoteToolbar() {
  return (
    <SelectionToolbarPrimitive.Root className="z-50 flex items-center rounded-full border border-black/10 bg-neutral-900 p-1 shadow-xl dark:border-white/10 dark:bg-white">
      <SelectionToolbarPrimitive.Quote className="flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium text-white transition hover:bg-white/10 dark:text-neutral-900 dark:hover:bg-black/5">
        <Quote className="h-3 w-3" /> Ask about this
      </SelectionToolbarPrimitive.Quote>
    </SelectionToolbarPrimitive.Root>
  );
}

/* ─── Composer (assistant-ui Composer + attachments + dictation) ─ */
const PLACEHOLDERS = [
  "Plan 3 days in Goa, budget ₹20k…",
  "Weekend from Mumbai under ₹10k…",
  "Beaches near Gokarna…",
  "Cheapest route to Jaipur…",
];

const iconBtn =
  "flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700 disabled:opacity-40 dark:hover:bg-white/10 dark:hover:text-neutral-100";

/** "/" commands: pick one and its template lands in the composer, ready to fill in. */
const SLASH_COMMANDS = [
  { id: "plan", label: "/plan", description: "Day-by-day trip plan", template: "Plan 3 days in <place> from <date>, budget ₹<amount> for 2 people" },
  { id: "weekend", label: "/weekend", description: "Weekend getaway ideas", template: "Weekend getaway from <city> under ₹<amount>" },
  { id: "weather", label: "/weather", description: "Forecast for real dates", template: "Weather in <place> this weekend?" },
  { id: "budget", label: "/budget", description: "Cost breakdown + buffer", template: "Estimate the budget for <days> days in <place> for <people> people" },
  { id: "route", label: "/route", description: "Distance & drive time", template: "How far is <from> from <to> by road?" },
  { id: "places", label: "/places", description: "Beaches, forts, food nearby", template: "Best <beaches|forts|restaurants> near <place>" },
  { id: "save", label: "/save", description: "Save + export PDF & calendar", template: "Save this trip and export PDF + calendar" },
  // Built-in commands, handled by the backend (same set as the CLI).
  { id: "help", label: "/help", description: "Commands and skills", template: "/help" },
  { id: "cost", label: "/cost", description: "Tokens and cost for this chat", template: "/cost" },
  { id: "compact", label: "/compact", description: "Summarize and continue", template: "/compact " },
  { id: "clear", label: "/clear", description: "Forget earlier messages", template: "/clear" },
  { id: "permissions", label: "/permissions", description: "What needs your approval", template: "/permissions" },
  { id: "mode", label: "/mode", description: "What asks for approval in this chat", template: "/mode " },
  { id: "refresh", label: "/refresh", description: "Use the latest settings and extensions", template: "/refresh" },
  { id: "model", label: "/model", description: "Model in use, backups; switch model", template: "/model" },
  { id: "style", label: "/style", description: "Answer style (concise, detailed…)", template: "/style" },
  { id: "export", label: "/export", description: "Download this chat", template: "/export" },
  { id: "doctor", label: "/doctor", description: "Check settings and extensions", template: "/doctor" },
  { id: "hooks", label: "/hooks", description: "Policy hooks on events", template: "/hooks" },
  { id: "memory", label: "/memory", description: "What I remember about you", template: "/memory" },
  { id: "remember", label: "/remember", description: "Remember a lasting fact", template: "/remember " },
  { id: "forget", label: "/forget", description: "Forget a fact", template: "/forget " },
  { id: "mcp", label: "/mcp", description: "MCP server and connections", template: "/mcp" },
  { id: "background", label: "/background", description: "Run in the background, get notified", template: "/background " },
  { id: "schedule", label: "/schedule", description: "Repeat on a schedule (cron | request)", template: "/schedule 0 9 * * 1 | " },
  { id: "runs", label: "/runs", description: "Recent background runs", template: "/runs" },
];

/** Agent Skills from the backend (skills/<name>/SKILL.md), appended once on first load. */
let skillsLoaded = false;
function loadSkillCommands() {
  if (skillsLoaded) return;
  skillsLoaded = true;
  apiGet<{ name: string; description: string }[]>("/api/skills")
    .then((skills) => {
      for (const s of skills) {
        if (SLASH_COMMANDS.some((c) => c.id === s.name)) continue;
        SLASH_COMMANDS.push({ id: s.name, label: `/${s.name}`, description: s.description, template: `/${s.name} ` });
      }
    })
    .catch(() => { skillsLoaded = false; });
}

const slashAdapter: TriggerAdapter = {
  categories: () => [{ id: "commands", label: "Commands" }],
  categoryItems: () => SLASH_COMMANDS.map(({ id, label, description }) => ({ id, type: "command", label, description })),
  search: (q) => {
    const s = q.toLowerCase();
    // Command names that start with the query come first ("/co" → /cost before /budget's "Cost…").
    const rank = (c: (typeof SLASH_COMMANDS)[number]) =>
      c.id.startsWith(s) ? 0 : c.id.includes(s) ? 1 : 2;
    return SLASH_COMMANDS
      .filter((c) => `${c.label} ${c.description}`.toLowerCase().includes(s))
      .sort((a, b) => rank(a) - rank(b))
      .map(({ id, label, description }) => ({ id, type: "command", label, description }));
  },
};

function SlashCommands() {
  const aui = useAui();
  React.useEffect(loadSkillCommands, []);
  return (
    <ComposerPrimitive.TriggerPopover
      char="/"
      adapter={slashAdapter}
      className="absolute bottom-full left-0 z-30 mb-2 w-72 overflow-hidden rounded-2xl border border-black/[0.08] bg-white p-1 shadow-2xl dark:border-white/10 dark:bg-neutral-900"
    >
      <ComposerPrimitive.TriggerPopover.Action
        removeOnExecute
        onExecute={(item) => {
          const cmd = SLASH_COMMANDS.find((c) => c.id === item.id);
          if (!cmd) return;
          aui.composer().setText(cmd.template);
          // Complete commands (/help, /cost, /clear) run at once; otherwise the reopened
          // "/" menu would swallow the next Enter.
          if (/^\/[a-z-]+$/.test(cmd.template)) aui.composer().send();
        }}
      />
      <ComposerPrimitive.TriggerPopoverItems>
        {(items) => [
          <div key="_h" className="px-2.5 pb-1 pt-1.5 text-[10px] font-bold uppercase tracking-wider text-neutral-400">Commands</div>,
          ...items.map((item, i) => (
          <ComposerPrimitive.TriggerPopoverItem
            key={item.id}
            item={item}
            index={i}
            className="flex w-full items-baseline gap-2 rounded-xl px-2.5 py-1.5 text-left outline-none data-[highlighted]:bg-orange-50 dark:data-[highlighted]:bg-orange-500/10"
          >
            <span className="font-mono text-[12.5px] font-semibold text-neutral-800 dark:text-neutral-100">{item.label}</span>
            <span className="truncate text-[11.5px] text-neutral-500 dark:text-neutral-400">{item.description}</span>
          </ComposerPrimitive.TriggerPopoverItem>
          )),
        ]}
      </ComposerPrimitive.TriggerPopoverItems>
    </ComposerPrimitive.TriggerPopover>
  );
}

function ComposerImage() {
  const att = useAuiState((s) => s.attachment);
  return (
    <AttachmentPrimitive.Root className="flex items-center gap-1.5 rounded-full border border-black/10 bg-neutral-50 py-1 pl-1 pr-2 text-xs text-neutral-600 shadow-sm dark:border-white/10 dark:bg-white/[0.04] dark:text-neutral-300">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={apiUrl(`/api/files/${att.id}`)} alt={att.name} className="h-6 w-6 rounded-full object-cover" />
      <span className="max-w-[8rem] truncate">
        <AttachmentPrimitive.Name />
      </span>
      <AttachmentPrimitive.Remove title="Remove" className="text-neutral-400 transition hover:text-red-500">
        <X className="h-3 w-3" />
      </AttachmentPrimitive.Remove>
    </AttachmentPrimitive.Root>
  );
}

/** Follow-ups typed while the agent works wait here, then go out in order. */
function QueuedMessages() {
  const { queued, unqueue, steerNow, isRunning } = useApp();
  if (!queued.length) return null;
  return (
    <div className="flex flex-col gap-1 px-1">
      {queued.map((q) => (
        <div key={q.id} className="flex items-center gap-2 rounded-xl bg-neutral-50 px-2.5 py-1.5 text-[12px] text-neutral-600 dark:bg-white/[0.04] dark:text-neutral-300">
          <span className="shrink-0 rounded-full bg-neutral-200 px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide text-neutral-500 dark:bg-white/10 dark:text-neutral-400">queued</span>
          <span className="min-w-0 flex-1 truncate">{q.text}</span>
          {isRunning && !q.attachments.length && (
            <button onClick={() => steerNow(q.id)} title="Add this to the answer being written now"
              className="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold text-orange-600 transition hover:bg-orange-50 dark:text-orange-400 dark:hover:bg-orange-500/10">
              Send now
            </button>
          )}
          <button onClick={() => unqueue(q.id)} title="Remove from queue" className="text-neutral-400 transition hover:text-red-500">
            <X className="h-3 w-3" />
          </button>
        </div>
      ))}
    </div>
  );
}

function Composer() {
  const { isRunning } = useApp();
  const [ph, setPh] = React.useState(0);

  React.useEffect(() => {
    const t = setInterval(() => setPh((p) => (p + 1) % PLACEHOLDERS.length), 3500);
    return () => clearInterval(t);
  }, []);

  return (
    <div className="w-full pb-3 pt-1">
      <ComposerPrimitive.Root className="relative mx-auto w-full max-w-3xl">
        <ComposerPrimitive.TriggerPopoverRoot>
          <SlashCommands />
          <ComposerPrimitive.AttachmentDropzone
            className={`flex w-full flex-col gap-1 rounded-[28px] border bg-white p-2 transition-all duration-200 data-[dragging]:border-dashed data-[dragging]:border-orange-400 dark:bg-neutral-900 ${
              isRunning
                ? "border-orange-300 shadow-[0_0_0_4px_rgba(249,115,22,0.1),0_8px_32px_rgba(0,0,0,0.08)]"
                : "border-black/[0.11] shadow-[0_2px_16px_rgba(0,0,0,0.06)] focus-within:border-orange-300 focus-within:shadow-[0_0_0_4px_rgba(249,115,22,0.1),0_8px_32px_rgba(0,0,0,0.09)] dark:border-white/10"
            }`}
          >
            <QueuedMessages />
            <ComposerPrimitive.Quote className="mx-1 flex items-start gap-2 rounded-xl border-l-2 border-orange-300 bg-orange-50/70 px-3 py-1.5 text-[12px] text-neutral-600 dark:bg-orange-500/10 dark:text-neutral-300">
              <CornerDownRight className="mt-0.5 h-3 w-3 shrink-0 text-orange-400" />
              <ComposerPrimitive.QuoteText className="line-clamp-2 min-w-0 flex-1 italic" />
              <ComposerPrimitive.QuoteDismiss title="Remove quote" className="shrink-0 text-neutral-400 transition hover:text-neutral-700">
                <X className="h-3 w-3" />
              </ComposerPrimitive.QuoteDismiss>
            </ComposerPrimitive.Quote>
            <div className="flex flex-wrap gap-2 px-1 empty:hidden">
              <ComposerPrimitive.Attachments components={{ Attachment: ComposerImage }} />
            </div>
            <ComposerPrimitive.If dictation>
              <div aria-live="polite" className="truncate px-2 text-xs text-rose-500">
                🎤 <ComposerPrimitive.DictationTranscript />…
              </div>
            </ComposerPrimitive.If>
            <div className="flex items-end gap-1">
              <ComposerPrimitive.AddAttachment title="Attach images" className={iconBtn}>
                <Plus className="h-5 w-5" />
              </ComposerPrimitive.AddAttachment>
              <ModePicker />
              <ComposerPrimitive.If dictation={false}>
                <ComposerPrimitive.Dictate title="Voice input" aria-label="Voice input" className={iconBtn}>
                  <Mic className="h-4 w-4" />
                </ComposerPrimitive.Dictate>
              </ComposerPrimitive.If>
              <ComposerPrimitive.If dictation>
                <ComposerPrimitive.StopDictation
                  title="Stop recording"
                  aria-label="Stop recording"
                  className="flex h-9 w-9 shrink-0 animate-pulse items-center justify-center rounded-full bg-red-500 text-white shadow-md"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                </ComposerPrimitive.StopDictation>
              </ComposerPrimitive.If>
              <ComposerPrimitive.Input
                autoFocus
                placeholder={isRunning ? "Add a follow-up — it'll run next…" : `${PLACEHOLDERS[ph]}  ·  type / for commands`}
                className="max-h-40 w-full resize-none bg-transparent px-1 py-2.5 text-left text-[15px] outline-none placeholder:text-neutral-400 dark:text-neutral-100"
              />
              <ThreadPrimitive.If running>
                <ComposerPrimitive.Cancel
                  title="Stop"
                  className="mb-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-neutral-900 text-white transition hover:bg-neutral-700 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                </ComposerPrimitive.Cancel>
              </ThreadPrimitive.If>
              <ComposerPrimitive.Send
                title={isRunning ? "Queue message" : "Send"}
                className="mb-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-neutral-900 to-neutral-700 text-white shadow-sm transition hover:from-neutral-800 hover:to-neutral-600 disabled:hidden dark:from-orange-500 dark:to-orange-600 dark:hover:from-orange-400 dark:hover:to-orange-500"
              >
                <ArrowUp className="h-4 w-4" strokeWidth={2.5} />
              </ComposerPrimitive.Send>
            </div>
          </ComposerPrimitive.AttachmentDropzone>
        </ComposerPrimitive.TriggerPopoverRoot>
      </ComposerPrimitive.Root>

      <p className="mt-2 text-center text-[11px] text-neutral-400">
        TripPilot can make mistakes. Costs are estimated.
      </p>
    </div>
  );
}

/* ─── Follow-up suggestions (assistant-ui Suggestions) ──────── */
function SuggChip() {
  const prompt = useAuiState((s) => s.suggestion.prompt);
  return (
    <SuggestionPrimitive.Trigger
      send
      className="animate-fade-up rounded-full border border-black/[0.08] bg-white px-3.5 py-1.5 text-xs font-medium text-neutral-600 shadow-sm transition hover:border-orange-300 hover:text-orange-600 dark:border-white/10 dark:bg-neutral-900 dark:text-neutral-300"
    >
      {prompt}
    </SuggestionPrimitive.Trigger>
  );
}

/* ─── Thread view (root) ────────────────────────────────────── */
export function ThreadView({ compact }: { compact: boolean }) {
  const col = `mx-auto w-full ${compact ? "max-w-none px-3" : "max-w-3xl px-4"}`;
  return (
    <ThreadPrimitive.Root className="flex min-h-0 w-full flex-1 flex-col">
      {/* Viewport is the scroll container so autoscroll + ScrollToBottom track position */}
      <ThreadPrimitive.Viewport className="relative flex min-h-0 flex-1 flex-col overflow-y-auto">
        <ThreadPrimitive.Empty>
          <div className={col}>
            <Home mini={compact} composer={<Composer />} />
          </div>
        </ThreadPrimitive.Empty>
        <div className={`${col} flex flex-col gap-6 py-5`}>
          <ThreadPrimitive.Messages
            components={{
              UserMessage: PamUserMessage,
              AssistantMessage: PamAssistantMessage,
            }}
          />
        </div>
        <QuoteToolbar />
        <div className="pointer-events-none sticky bottom-3 z-10 mt-auto flex justify-center">
          <ThreadPrimitive.ScrollToBottom
            title="Scroll to latest"
            className="pointer-events-auto rounded-full border border-black/[0.09] bg-white px-3 py-1.5 text-xs font-medium text-neutral-500 shadow-md transition hover:text-neutral-800 disabled:invisible dark:border-white/10 dark:bg-neutral-900 dark:text-neutral-400 dark:hover:text-neutral-100"
          >
            ↓ Latest
          </ThreadPrimitive.ScrollToBottom>
        </div>
      </ThreadPrimitive.Viewport>
      <ThreadPrimitive.If empty={false}>
        <div className={col}>
          <ThreadPrimitive.If running={false}>
            <div className="mb-2 flex flex-wrap gap-2 empty:hidden">
              <ThreadPrimitive.Suggestions components={{ Suggestion: SuggChip }} />
            </div>
          </ThreadPrimitive.If>
          <Composer />
        </div>
      </ThreadPrimitive.If>
    </ThreadPrimitive.Root>
  );
}
