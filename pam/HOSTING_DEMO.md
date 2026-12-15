# Public demo mode (Render free backend + Vercel Hobby frontend)

Set `DEMO_MODE=1` on the backend. Everything below is inert without it; local behaviour is unchanged.

## Backend env vars (Render)
| Name | Purpose | Default |
|---|---|---|
| `DEMO_MODE` | turns hosted mode on | off |
| `DEMO_ACCESS_TOKEN` | shared demo token every API call must carry | none (all calls refused) |
| `DEMO_FRONTEND_ORIGIN` | the only CORS origin, e.g. `https://your-app.vercel.app` (comma-separate for several) | none (no cross-origin access) |
| `DEMO_RATE_PER_MIN` | requests per IP per minute | 60 |
| `DEMO_RUN_RATE_PER_HOUR` | model runs (`/api/chat`, `/resume`, `/runs`) per IP per hour | 20 |
| `DEMO_DAILY_MAX_RUNS` | global runs per UTC day, all visitors | 150 |
| `DEMO_DAILY_MAX_TOKENS` | global tokens per UTC day | 1500000 |
| `DEMO_DAILY_MAX_COST_USD` | global estimated cost per UTC day | 1.0 |
| `DEMO_SSE_KEEPALIVE_SECONDS` | idle seconds before an SSE `: keepalive` comment | 15 |

Set a cap to `0` to disable it. Existing per-run budgets (`PAM_RUN_*`, `settings.json`) stay on. The provider
keys stay as they are today, set in Render, never in the repo. Suggested: `PAM_MAX_RUNS=2` to keep concurrent
runs (and RAM) low. Most configured models are free-tier, so their estimated cost is 0: the run and token caps
are what actually bound usage.

Start command (single worker): `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1`
Health check path: `/api/health` (unauthenticated).

## Frontend env vars (Vercel)
`NEXT_PUBLIC_PAM_API` = backend URL, `NEXT_PUBLIC_DEMO_TOKEN` = same value as `DEMO_ACCESS_TOKEN`.

## Token mechanism
The browser sends `X-Demo-Token: <token>` on every API call. `<img>`/`<a>` links (uploaded files, PDF/ICS
exports, chat export) cannot set headers, so those GET routes also accept `?demo_token=`. Only
`/api/health` and CORS preflight are open.

Tradeoff: `NEXT_PUBLIC_*` is bundled into the browser JavaScript, so anyone who opens the site can read the token.
It only keeps bots and casual crawlers off the API. The real protection is the per-IP rate limit and the global
daily cap. A server-side Next.js proxy would hide the token, but it adds a hop and puts the long SSE stream
behind Vercel function time limits, so it was not used.

## What demo mode changes
- All `/api/*` and `/mcp` routes need the token, except `/api/health`.
- Closed (403): `/api/admin/*`, `/mcp`, `/api/memory`, `/api/upload`, `/api/schedules`, `/api/triggers`, `/api/mcp`.
- Email (`email_itinerary`, `gmail_send`, reminders, run notifications) returns `SIMULATED email` and never opens SMTP.
  Bookings were already `SBX-*` / SIMULATED. The scheduler is off by default.
- CORS allows only `DEMO_FRONTEND_ORIGIN`. The demo gate replaces the `PAM_TOKEN` write gate, so `PAM_TOKEN` stays private.
- SSE responses send `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`, and keepalive comments.
- `trips.db` and `checkpoints.db` are created on first start, so an empty or reset disk is fine. Data is lost on restart.
- The frontend shows a "Waking up" banner while `/api/health` is not answering (Render free cold start).

## Known limits
- Visitors share one database: there are no accounts, so a visitor can list other visitors' chats. Do not put real personal data in the demo.
- `X-Forwarded-For` is trusted for the client IP (correct behind Render's proxy).
- Rate-limit and daily counters are in memory and reset on restart or sleep.

## Memory
Measured locally (Linux, CPython 3.12, `DEMO_MODE=1`, empty DB, VmRSS): 117 MB when startup logs `[demo]`,
172 MB a few seconds later once startup finished (steady while idle, before any model run). A model run adds the agent graph and request buffers,
estimated at tens of MB. Expected peak is well under 512 MB with one worker and `PAM_MAX_RUNS=2`. Startup logs
`[demo] ... rss=... MB`.
