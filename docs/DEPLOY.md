# Deploying TripPilot for free (Render backend + Vercel frontend)

You run every step yourself. Nothing here needs a paid plan or a card. Expect 45 to 60 minutes.

Files this guide relies on: `render.yaml` (repo root), `pam/backend/.env.example`, `pam/HOSTING_DEMO.md`.

| Piece | Host | Root directory | URL you will get |
|---|---|---|---|
| Backend (FastAPI, SSE) | Render free web service | `pam/backend` | `https://tripilot-backend.onrender.com` (the name may differ) |
| Frontend (Next.js 14) | Vercel Hobby | `pam/frontend-next` | `https://<project>.vercel.app` |

## 0. Before you start: the secret scan

Read `/home/dnif/tripilot/.agents/tasks/hosting-prep/secret-scan.md`. Result: **not fully clean**. An old `pam/frontend-next/.env.local` containing a `NEXT_PUBLIC_PAM_TOKEN` value is in the git history of several branches. No provider keys (Gemini, OpenRouter, Mistral, Serper, Langfuse) were found in history.

Choose one:

- **Recommended, clean-history publish.** Create the GitHub repo from the files only, with no old history (step 2, option A). The leaked token never leaves your machine.
- **Keep history.** Only do this after rewriting history with `git filter-repo` to drop `pam/frontend-next/.env.local`, or if you accept the exposure. Either way, never reuse that old `PAM_TOKEN`. The deploy generates fresh tokens (step 4).

## 1. Create accounts

1. GitHub: https://github.com/signup
2. Render: https://dashboard.render.com/register. Choose "Sign in with GitHub".
3. Vercel: https://vercel.com/signup. Choose "Hobby" and "Continue with GitHub".
4. Install the GitHub CLI if you want to use `gh`: https://cli.github.com, then run `gh auth login`.

## 2. Create the GitHub repo and push

Work from the worktree, which has the hardened `.gitignore`, `render.yaml` and demo mode: `/home/dnif/tripilot/.worktrees/hosting-prep`. Do not push from the original tree.

First confirm no secrets are staged:

```bash
cd /home/dnif/tripilot/.worktrees/hosting-prep
git status --short                       # should be empty
git ls-files | grep -E '(^|/)\.env($|\.)|\.db($|-)|LLM_KEYS_INVENTORY' # should print only .env.example
```

### Option A (recommended): fresh repo, no history

```bash
rm -rf /tmp/tripilot-publish && mkdir /tmp/tripilot-publish
cd /home/dnif/tripilot/.worktrees/hosting-prep
git archive HEAD | tar -x -C /tmp/tripilot-publish   # tracked files only
cd /tmp/tripilot-publish
git init -b main
git add -A
git commit -m "Initial commit: TripPilot demo"
gh repo create tripilot --public --source=. --push
```

If you prefer a private repo, use `--private`. Render and Vercel can both read private repos from the GitHub apps you authorize.

### Option B: push with history (only after cleaning it)

```bash
cd /home/dnif/tripilot/.worktrees/hosting-prep
gh repo create tripilot --public
git remote add origin https://github.com/<your-user>/tripilot.git
git push -u origin hosting-prep:main
```

Run Option B only after the history is rewritten. Do not push other branches.

## 3. Generate two fresh tokens

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # run twice
```

Use the first as `DEMO_ACCESS_TOKEN` and `NEXT_PUBLIC_DEMO_TOKEN` (same value on both sides). Use the second as `PAM_TOKEN`. Do not reuse the token from the old `.env.local`. Keep them in a password manager, not in a chat.

## 4. Render: create the backend

1. In Render choose **New +** then **Blueprint**. Connect your GitHub account and pick the `tripilot` repo.
2. Render reads `render.yaml` and proposes the service `tripilot-backend`. It sets these for you:
   - Root directory `pam/backend`, build `pip install -r requirements.txt`
   - Start: `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1` (one worker is required: rate limits and run state are in memory)
   - Health check `/api/health`, plan `free`, `PYTHON_VERSION=3.12.8`, `DEMO_MODE=1`, `PAM_MAX_RUNS=2`
3. Render then asks for each variable marked `sync: false`. Paste values as follows. Never paste them into the repo.

| Variable | Value |
|---|---|
| `DEMO_ACCESS_TOKEN` | first token from step 3 |
| `DEMO_FRONTEND_ORIGIN` | a placeholder for now, `https://placeholder.vercel.app`. You fix it in step 6. |
| `PAM_TOKEN` | second token from step 3 |
| `GEMINI_API_KEY` | same value you use locally. This is the default model (Gemini Flash-Lite). |
| `OPENROUTER_API_KEY` | same value as local |
| `MISTRAL_API_KEY` | same value as local |
| `COHERE_API_KEY` | same value as local |
| `CONN_SERPER_KEY` | same value as local (web search) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | same as local, or leave empty to skip tracing |

**Where to find your existing keys by name.** Open `pam/backend/.env` on your machine and copy the line for each name above. Some provider keys are not in `.env`. The backend also reads them from `~/.local/share/opencode/auth.json` (entries named `openrouter`, `mistral`, `cohere`, `groq`, `cerebras`) when the environment variable is missing. Render has no such file, so copy those values into the Render variables too. Open the file locally and copy the value yourself.

Optional tuning variables, all in `.env.example`: `DEMO_RATE_PER_MIN`, `DEMO_RUN_RATE_PER_HOUR`, `DEMO_DAILY_MAX_RUNS`, `DEMO_DAILY_MAX_TOKENS`, `DEMO_DAILY_MAX_COST_USD`, `DEMO_SSE_KEEPALIVE_SECONDS`. Defaults are fine.

4. Click **Apply**. The first build takes several minutes.
5. When it shows **Live**, copy the service URL, for example `https://tripilot-backend.onrender.com`.
6. Check it: open `<backend-url>/api/health` in a browser. You should see JSON with `"ok": true`.

### Manual alternative (no Blueprint)

**New + > Web Service**, pick the repo, then: Runtime Python 3, Root Directory `pam/backend`, Build `pip install -r requirements.txt`, Start `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1`, Instance type Free, Health Check Path `/api/health`. Add the same variables, plus `PYTHON_VERSION=3.12.8`, `DEMO_MODE=1`, `PAM_MAX_RUNS=2`.

## 5. Vercel: create the frontend

1. In Vercel choose **Add New... > Project** and import the `tripilot` repo.
2. Set **Root Directory** to `pam/frontend-next` (click Edit). Framework preset: Next.js (auto-detected). Leave build and output settings at their defaults. No `vercel.json` is needed.
3. Under **Environment Variables** add, for Production (and Preview if you want):

| Name | Value |
|---|---|
| `NEXT_PUBLIC_PAM_API` | the Render URL from step 4, with no trailing slash |
| `NEXT_PUBLIC_DEMO_TOKEN` | the same value as `DEMO_ACCESS_TOKEN` |

   Do not set `NEXT_PUBLIC_PAM_TOKEN`. `NEXT_PUBLIC_*` values end up in the browser JavaScript, so anyone who opens the site can read the demo token. That is expected: the per-IP rate limits and the daily caps on the backend are what protect your keys. Never put a provider key or `PAM_TOKEN` in a `NEXT_PUBLIC_` variable.
4. Click **Deploy**. Copy the production URL, for example `https://tripilot-xyz.vercel.app`. If you add a custom domain later, use that instead.

## 6. Set the CORS origin to the Vercel URL

The backend only accepts browser calls from `DEMO_FRONTEND_ORIGIN`.

1. Render > `tripilot-backend` > **Environment**.
2. Edit `DEMO_FRONTEND_ORIGIN` to your exact Vercel URL: `https://tripilot-xyz.vercel.app`. Use `https`, no trailing slash, no path.
3. Save. Render redeploys automatically (about a minute).

If you use several origins, such as a custom domain too, comma-separate them. Vercel preview URLs are different origins and will be blocked unless you list them.

## 7. Smoke test

Open the Vercel URL. The first call can show "Waking up the demo server" for 30 to 60 seconds while Render starts.

- [ ] **One plan.** Ask for "Plan a 3-day trip to Lisbon for 2 people, mid budget". The answer streams in and an itinerary appears.
- [ ] **One approval flow.** Ask it to book a hotel or send the itinerary by email. An approval prompt should appear. Approve it. The result says `SIMULATED` (bookings are `SBX-*` references, email is "SIMULATED email"). No real email or booking happens.
- [ ] **One off-topic refusal.** Ask something unrelated, such as "Write me a Python script to scrape a website". The agent declines and steers back to travel.
- [ ] Browser DevTools > Network: API calls return 200 and carry `X-Demo-Token`. No CORS errors in the console.

## 8. Before you share the link

Render free spins the service down after 15 minutes without traffic and takes roughly 30 to 60 seconds to wake. Open `<backend-url>/api/health` a couple of minutes before you send the link or start a screen recording, and wait for `"ok": true`. Reviewers who arrive cold will see the "Waking up" banner instead of an error. Everything in memory (rate counters, daily caps) and the SQLite data reset on each sleep or restart.

Add to your email to the employer: the demo is a shared sandbox with simulated bookings and email, and may be slow on first load.

## 9. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Browser console shows a CORS error | `DEMO_FRONTEND_ORIGIN` does not exactly match the Vercel URL (scheme, host, trailing slash). Fix it in Render and wait for the redeploy. |
| Every API call returns 401 | `NEXT_PUBLIC_DEMO_TOKEN` on Vercel differs from `DEMO_ACCESS_TOKEN` on Render, or you changed it without redeploying Vercel. `NEXT_PUBLIC_*` values are baked at build time, so redeploy after any change. |
| Calls go to `127.0.0.1:8101` | `NEXT_PUBLIC_PAM_API` is not set, or was added after the build. Set it and redeploy. |
| 429 "rate limited" or daily cap message | You hit a per-IP or global cap. Wait, or raise `DEMO_RUN_RATE_PER_HOUR` or `DEMO_DAILY_MAX_RUNS` on Render. Counters reset on restart and at UTC midnight. |
| 403 on admin, upload, memory, schedules | Intended. Those routes are closed in demo mode. |
| Banner "Waking up the demo server" stays | Check the Render logs. Open `<backend-url>/api/health` directly. The build may have failed or the service is still starting. |
| Render build fails on `pip install` | Check the Python version is 3.12.x (`PYTHON_VERSION`). Read the first error in the build log. |
| Render shows "Out of memory" and restarts | Free tier has 512 MB. Keep `PAM_MAX_RUNS=2` and one worker. Do not raise either. |
| Render deploy fails the health check | The app did not bind to `$PORT`. Use the start command exactly as given, with `--host 0.0.0.0 --port $PORT`. |
| Chat answers "model failed", "key missing" or 401 from a provider | The provider key is missing or wrong on Render. Keys stored only in `auth.json` locally must be added as Render variables. Gemini is the default, so check `GEMINI_API_KEY` first. Free tiers also rate-limit. Try another model in the picker. |
| Streaming stalls or arrives all at once | A proxy is buffering. The backend already sends `X-Accel-Buffering: no` and keepalives. Check you call the Render URL directly and not through a Vercel rewrite. |
| Vercel build fails | Confirm Root Directory is `pam/frontend-next`. Run `npm ci && npm run build` locally in that folder to reproduce. |
| Images or PDF/ICS links return 401 | Those links use `?demo_token=`. Make sure `NEXT_PUBLIC_DEMO_TOKEN` is set on Vercel and redeployed. |
| Chat history is gone | Expected. Render free has no persistent disk, so SQLite resets on every restart. |

## 10. Rotating and shutting down

- To rotate the demo token, change `DEMO_ACCESS_TOKEN` on Render and `NEXT_PUBLIC_DEMO_TOKEN` on Vercel, then redeploy both.
- To stop all spending exposure, suspend the Render service or set `DEMO_DAILY_MAX_RUNS=1`.
- If a provider key leaks, revoke it at the provider and replace it on Render.
