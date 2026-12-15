# legacy/

`rk-sdk-agent-ui/` is an older, unrelated app (a rebrand proxy in front of `opencode web`).
It is not part of TripPilot and is not used by Render or Vercel. It lives here only so the
repo root has no `package.json`, which keeps hosting platforms from mis-detecting a Node app.
Run it with `npm --prefix legacy/rk-sdk-agent-ui start`.
