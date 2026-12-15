# TripPilot 5-minute demo script

Setup: backend :8101 + app :8201 live, Langfuse dashboard open (US host).

## 1. Plan (0:00–1:30)
Type: **"Plan 3 days in Goa next week, budget ₹20k"**
→ Watch the activity dropdown stream live: weather check, researcher +
logistics sub-agents, budget math. It auto-collapses to
"Searched N sources, used M tools · Xs". Point out: real dates, real
weather, sources with favicons, budget table that adds up.

## 2. Memory (1:30–2:15)
Type: **"Make it cheaper"** → same thread, checkpointer reuses the plan;
new budget table, still within limit.

## 3. Save + files (2:15–3:15)
Type: **"Save it, export a PDF and add it to my calendar"**
→ "Saved: …" chip in chat + Trip panel; download buttons for PDF/`.ics`
(open the PDF). Trip panel lists it via `/api/trips`.

## 4. Approval: email (3:15–4:00)
Type: **"Email it to me at friend@example.com"** → stream pauses,
approval card appears inline AND pinned above the composer.
Show edit-args, then Approve → email sends, run completes.

## 5. Approval: sandbox booking (4:00–4:40)
Type: **"Book a hotel near Baga under ₹3k"** → approval card with
SIMULATED badge → Approve → `SBX-…` confirmation, "no payment made".

## 6. Langfuse (4:40–5:00)
Open the trace (↗ "View trace" on the answer): graph view with sub-agents,
cost/latency, prompt version (`trip-planner-main` production), masked I/O,
`human_approval` + rule-eval scores. Mention dataset `trippilot-v1` +
experiment runs for regression checks.
