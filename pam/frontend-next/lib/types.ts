export type StepStatus = "running" | "done" | "error";

export interface TodoItem {
  content: string;
  status: string;
}

export interface Source {
  title: string;
  url: string;
}

export interface Artifact {
  kind: "pdf" | "ics" | "md";
  url: string;
  name: string;
}

export interface TripRef {
  trip_id: string;
  title: string;
}

export type Step =
  | { kind: "thinking"; id: string; text: string; status: StepStatus; parentId?: string | null }
  | { kind: "tool"; id: string; tool: string; args: unknown; result?: unknown;
      error?: string; sources?: Source[]; artifact?: Artifact; trip?: TripRef;
      status: StepStatus; startedAt?: string; latencyMs?: number; parentId?: string | null;
      /** Client clock (ms) at start/end, for assistant-ui tool-call timing. */
      startMs?: number; endMs?: number }
  | { kind: "subagent"; id: string; name: string; task: unknown;
      status: StepStatus; parentId?: string | null; children: Step[] }
  | { kind: "plan"; id: string; todos: TodoItem[] }
  | { kind: "approval"; id: string; interruptId: string; tool: string; args: unknown;
      description: string; status: "pending" | "approved" | "edited" | "rejected" };

export interface Question {
  id: string;
  question: string;
  options: string[];
}

export interface PlanApproval {
  id: string;
  plan: string;
  status: "pending" | "approve" | "edit" | "reject";
}

export interface Notice {
  kind: string;
  message: string;
}

export interface SSEEvent {
  type: string;
  [k: string]: unknown;
}

/** Permission mode per chat (backend agent/settings.py). */
export type ChatMode = "default" | "accept-writes" | "plan" | "autonomous";

export interface ThreadRow {
  thread_id: string;
  title: string;
  count: number;
  last_at: string;
  archived?: boolean;
  /** The mode in force: its own choice, else the default mode. */
  mode?: ChatMode;
  trip?: {
    destination?: string;
    start_date?: string;
    days?: number;
    budget?: number;
  } | null;
}

export interface PendingFile {
  file_id: string;
  name: string;
}

export interface ProviderModel {
  id: string;
  label: string;
  verified: boolean;
}

export interface Provider {
  id: string;
  label: string;
  configured: boolean;
  models: ProviderModel[];
}

export interface ProvidersData {
  default: { provider: string; model: string };
  providers: Provider[];
}
