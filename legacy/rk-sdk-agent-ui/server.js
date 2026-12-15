/** rk-sdk-agent-ui: rebrand proxy in front of `opencode web` (127.0.0.1:4096).
 * - Every page shows "RK SDK Agent", zero "opencode" mentions in UI text
 * - New color theme (deep purple + cyan) + RK badge on every page
 * - Functional strings (x-opencode-* API headers, chunk paths, theme fetches) kept intact
 */
import express from "express";
import http from "http";
import net from "node:net";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// false -> serve original JS bundle (page works, dialogs unbranded) if rebrand breaks syntax
let JS_SAFE = true;

const UPSTREAM = "127.0.0.1";
const UPSTREAM_PORT = 4096;
const PORT = Number(process.env.RK_AGENT_UI_PORT || 5000);

const BRAND = "RK SDK Agent";
const BRAND_SLUG = "rk-sdk-agent";
const SLOT = (i) => `@@RKPROTECT${i}@@`;

// Functional tokens that must NOT be renamed (API would break)
const PROTECTED = [
  "x-opencode-directory",
  "x-opencode-ticket",
  "x-opencode-workspace",
  "https://opencode.ai/desktop-theme.json",
  "https://opencode.ai/changelog.json",
];

const RK_THEME_CSS = `
html[data-color-scheme="dark"]{
  --v2-background-bg-deep:#0e0818 !important;
  --v2-background-bg-base:#150c28 !important;
  --v2-background-bg-accent:#150c28 !important;
  --v2-text-text-base:#f4f4f6 !important;
  --v2-text-text-muted:#c2c2d1 !important;
  --v2-text-text-faint:#9c9cae !important;
  --v2-text-text-accent:#22d3ee !important;
  --v2-text-text-accent-hover:#67e8f9 !important;
  background:#0e0818 !important;
}
html[data-color-scheme="light"]{
  --v2-background-bg-deep:#f3f0fa !important;
  --v2-background-bg-base:#faf8ff !important;
  --v2-text-text-accent:#0e7490 !important;
  --v2-text-text-accent-hover:#155e75 !important;
}
body::after{
  content:"${BRAND}";
  position:fixed;bottom:10px;right:12px;z-index:99999;
  font:700 11px/1 system-ui,sans-serif;letter-spacing:.08em;
  color:#0e0818;background:linear-gradient(135deg,#22d3ee,#a78bfa);
  padding:6px 12px;border-radius:999px;pointer-events:none;
  box-shadow:0 2px 12px rgba(34,211,238,.45);
}`;

const RK_FAVICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="20" fill="#0e0818"/><rect x="6" y="6" width="84" height="84" rx="16" fill="none" stroke="#22d3ee" stroke-width="4"/><text x="48" y="62" font-family="system-ui,sans-serif" font-size="38" font-weight="800" fill="#22d3ee" text-anchor="middle">RK</text></svg>`;

// Only human-readable text (quoted strings WITH spaces) gets rebranded.
// Code identifiers, keys, paths, storage names (no spaces) stay exact -> app keeps working.
function fixText(s) {
  return s.split("OpenCode").join(BRAND)
    .split("opencode.ai").join(BRAND_SLUG)
    .split("Opencode").join(BRAND)
    .split("opencode").join(BRAND_SLUG)
    .split("OPENCODE").join("RK_SDK_AGENT");
}

function rebrand(text, mode) {
  if (mode === "manifest") return fixText(text); // pure display JSON, safe to fully rebrand
  const slots = [];
  const stash = (m) => {
    slots.push(m);
    return SLOT(slots.length - 1);
  };
  // protect quoted keys containing opencode (i18n keys, import map) - renaming keys breaks lookups
  text = text.replace(/"[^"\n]*opencode[^"\n]*":/gi, stash);
  // protect functional tokens (API headers, theme JSON fetches)
  for (const p of PROTECTED) text = text.split(p).join(stash(p));
  if (mode === "html") text = text.split("<title>OpenCode</title>").join(`<title>${BRAND}</title>`);
  else text = text.replace(/([,{])opencode:"OpenCode"/g, `$1opencode:"${BRAND}"`); // theme picker label only, key intact
  // rebrand display sentences only: quoted spans with a space but NO code chars (;{}=+).
  // (blocks inside-out matches like '")...code;...code("...' that would corrupt identifiers)
  const Q = `[^"\\n;{}=+]*`;
  text = text.replace(new RegExp(`"${Q}\\s${Q}"`, "g"), (m) => fixText(m));
  const Q1 = `[^'\\n;{}=+]*`;
  text = text.replace(new RegExp(`'${Q1}\\s${Q1}'`, "g"), (m) => fixText(m));
  // point icon URLs to local RK favicon
  text = text.split("https://opencode.ai/favicon.svg").join("/favicon-rk.svg");
  text = text.split("https://opencode.ai/favicon-96x96-v3.png").join("/favicon-rk.svg");
  text = text.replace(/@@RKPROTECT(\d+)@@/g, (_, i) => slots[+i]);
  return text;
}

const TEXT_TYPES = ["text/html", "application/javascript", "text/javascript", "text/css", "application/manifest+json"];
const isText = (ct) => TEXT_TYPES.some((t) => String(ct || "").includes(t));

// ---- RK model catalog policy: dropdown shows ONLY free OpenCode + free OpenRouter + tested Groq/Cerebras/Cohere free-tier ----
const FREE_PROVIDERS = ["opencode", "openrouter", "groq", "cerebras", "cohere"];
const API_FILTER_PATHS = ["/provider", "/config/providers", "/api/model", "/api/provider", "/config"];
const DEFAULT_FREE_MODEL = "opencode/muse-spark-1.3-contributor-free";
// Groq free-tier chat models verified working via live chat-completion tests.
// Catalog list prices are nonzero (free tier is quota-based), so these bypass the cost===0 check.
const GROQ_FREE_MODELS = new Set([
  "qwen/qwen3.8-27b",
  "openai/gpt-oss-20b",
  "openai/gpt-oss-120b",
]);
// Cerebras free-tier chat models (active, toolcall-capable in upstream /provider catalog).
// IDs are bare (no slash prefix) unlike Groq. Free tier is quota-based, so bypass cost===0 check.
const CEREBRAS_FREE_MODELS = new Set([
  "gpt-oss-120b",
  "qwen-3.8-27b",
]);
// Cohere trial-key chat models (1000 calls/month, toolcall-capable).
// One per family to satisfy the web UI's latest-per-family auto-display.
const COHERE_FREE_MODELS = new Set([
  "command-a-03-2025",
  "command-r-plus-08-2024",
  "north-mini-code-1-0",
]);
// Web UI compatibility: the model picker auto-hides catalog models released more
// than ~6 months ago unless the user explicitly enables them in "Manage models"
// (client rule: visible = user-show OR released-within-6-months OR dateless).
// Upstream dates gpt-oss at 2025-08-05, so advertise allowlisted free-tier models
// with a fresh release date (days-ago offsets keep per-family ordering stable:
// gpt-oss-120b newer than gpt-oss-20b, qwen untouched). Explicit user "hide"
// toggles still win — this only affects the automatic branch.
const RECENCY_DAYS_AGO = {
  "groq/openai/gpt-oss-20b": 30,
  "groq/openai/gpt-oss-120b": 0,
  "cerebras/gpt-oss-120b": 0,
  "cohere/command-a-03-2025": 0,
  "cohere/command-r-plus-08-2024": 1,
};
function freshenReleaseDate(providerID, m) {
  if (!m || typeof m !== "object") return m;
  const key = providerID + "/" + (m.id || "");
  if (!(key in RECENCY_DAYS_AGO)) return m;
  const d = new Date(Date.now() - RECENCY_DAYS_AGO[key] * 86400000);
  m.release_date = d.toISOString().slice(0, 10);
  return m;
}
const isFreeId = (providerID, id) =>
  (providerID === "opencode" && /-free$/.test(id || "")) ||
  (providerID === "openrouter" && /:free$/.test(id || "")) ||
  (providerID === "groq" && GROQ_FREE_MODELS.has(id)) ||
  (providerID === "cerebras" && CEREBRAS_FREE_MODELS.has(id)) ||
  (providerID === "cohere" && COHERE_FREE_MODELS.has(id));
const v1Cost = (m) => { const c = m?.cost || {}; return { input: Number(c.input || 0), output: Number(c.output || 0) }; };
const v2Cost = (m) => { let c = m?.cost; if (Array.isArray(c)) c = c[0] || {}; c = c || {}; return { input: Number(c.input || 0), output: Number(c.output || 0) }; };
function keepV1Model(providerID, m) {
  if (!isFreeId(providerID, m?.id)) return false;
  if (m?.status && m.status !== "active") return false;
  if (providerID === "groq" || providerID === "cerebras" || providerID === "cohere") return true; // allowlisted free-tier models (quota-based, nonzero list price)
  const c = v1Cost(m);
  return c.input === 0 && c.output === 0;
}
function keepV2Model(m) {
  if (!FREE_PROVIDERS.includes(m?.providerID)) return false;
  if (!isFreeId(m.providerID, m?.id)) return false;
  if (m?.status && m.status !== "active") return false;
  if (m?.enabled === false) return false;
  if (m?.providerID === "groq" || m?.providerID === "cerebras" || m?.providerID === "cohere") return true; // allowlisted free-tier models (quota-based, nonzero list price)
  const c = v2Cost(m);
  return c.input === 0 && c.output === 0;
}

// OpenRouter free models are missing from upstream /api/model, so mirror them
// from the stable upstream /provider catalog (refreshed in background).
let OR_CACHE = { v1provider: null, v2rows: [], v2provider: null, at: 0 };
function v1ToV2Row(providerID, m) {
  const caps = m.capabilities || {};
  const keys = (o) => Object.keys(o || {}).filter((k) => o[k]);
  const cost = m.cost || {};
  const cache = cost.cache || {};
  let released = 0;
  try { released = m.release_date ? Date.parse(m.release_date) || 0 : 0; } catch {}
  return {
    id: m.id, providerID, family: m.family, name: m.name || m.id,
    api: { id: m.id, type: "aisdk", package: m.api?.npm || "@ai-sdk/openai-compatible", url: m.api?.url || "https://openrouter.ai/api/v1" },
    capabilities: { tools: !!caps.toolcall, input: keys(caps.input), output: keys(caps.output) },
    request: { headers: {}, body: {} },
    variants: [],
    time: { released },
    cost: [{ input: cost.input || 0, output: cost.output || 0, cache: { read: cache.read || 0, write: cache.write || 0 } }],
    status: m.status || "active",
    enabled: true,
    limit: m.limit || {},
  };
}
async function refreshOpenRouterCache() {
  try {
    const r = await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}/provider`);
    if (!r.ok) return;
    const data = await r.json();
    const or = (data.all || []).find((p) => p.id === "openrouter");
    if (!or) return;
    const models = {};
    for (const [id, m] of Object.entries(or.models || {})) if (keepV1Model("openrouter", m)) models[id] = m;
    OR_CACHE = {
      v1provider: { ...or, models },
      v2rows: Object.values(models).map((m) => v1ToV2Row("openrouter", m)),
      v2provider: { id: "openrouter", name: or.name || "OpenRouter", api: { type: "aisdk", package: "@ai-sdk/openai-compatible", url: "https://openrouter.ai/api/v1" }, request: { headers: {}, body: {} } },
      at: Date.now(),
    };
    console.log(`✅ OpenRouter free catalog cached (${OR_CACHE.v2rows.length} models)`);
  } catch (e) {
    console.error("⚠️ openrouter catalog refresh failed:", e.message);
  }
}
// Groq free models are missing from upstream /api/model (only opencode+ollama there),
// so mirror the allowlisted ones from the stable upstream /provider catalog.
let GQ_CACHE = { v1provider: null, v2rows: [], v2provider: null, at: 0 };
function v1ToV2RowGroq(m) {
  const row = v1ToV2Row("groq", m);
  // keep Groq's own AI SDK package; upstream url is "" (provider default baseURL)
  row.api = { id: m.id, type: "aisdk", package: (m.api && m.api.npm) || "@ai-sdk/groq", url: (m.api && m.api.url) || "" };
  return row;
}
async function refreshGroqCache() {
  try {
    const r = await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}/provider`);
    if (!r.ok) return;
    const data = await r.json();
    const gq = (data.all || []).find((p) => p.id === "groq");
    if (!gq) return;
    const models = {};
    for (const [id, m] of Object.entries(gq.models || {})) if (keepV1Model("groq", m)) models[id] = freshenReleaseDate("groq", m);
    GQ_CACHE = {
      v1provider: { ...gq, models },
      v2rows: Object.values(models).map(v1ToV2RowGroq),
      v2provider: { id: "groq", name: gq.name || "Groq", api: { type: "aisdk", package: "@ai-sdk/groq", url: "https://api.groq.com/openai/v1" }, request: { headers: {}, body: {} } },
      at: Date.now(),
    };
    console.log(`✅ Groq free catalog cached (${GQ_CACHE.v2rows.length} models)`);
  } catch (e) {
    console.error("⚠️ groq catalog refresh failed:", e.message);
  }
}
// Cerebras free models are missing from upstream /api/model (only opencode+ollama there),
// so mirror the allowlisted ones from the stable upstream /provider catalog.
let CB_CACHE = { v1provider: null, v2rows: [], v2provider: null, at: 0 };
function v1ToV2RowCerebras(m) {
  const row = v1ToV2Row("cerebras", m);
  // keep Cerebras' own AI SDK package; upstream url is "" (provider default baseURL)
  row.api = { id: m.id, type: "aisdk", package: (m.api && m.api.npm) || "@ai-sdk/cerebras", url: (m.api && m.api.url) || "" };
  return row;
}
async function refreshCerebrasCache() {
  try {
    const r = await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}/provider`);
    if (!r.ok) return;
    const data = await r.json();
    const cb = (data.all || []).find((p) => p.id === "cerebras");
    if (!cb) return;
    const models = {};
    for (const [id, m] of Object.entries(cb.models || {})) if (keepV1Model("cerebras", m)) models[id] = freshenReleaseDate("cerebras", m);
    CB_CACHE = {
      v1provider: { ...cb, models },
      v2rows: Object.values(models).map(v1ToV2RowCerebras),
      v2provider: { id: "cerebras", name: cb.name || "Cerebras", api: { type: "aisdk", package: "@ai-sdk/cerebras", url: "https://api.cerebras.ai/v1" }, request: { headers: {}, body: {} } },
      at: Date.now(),
    };
    console.log(`✅ Cerebras free catalog cached (${CB_CACHE.v2rows.length} models)`);
  } catch (e) {
    console.error("⚠️ cerebras catalog refresh failed:", e.message);
  }
}
// Cohere trial-key models are missing from upstream /api/model,
// so mirror the allowlisted ones from the stable upstream /provider catalog.
let CH_CACHE = { v1provider: null, v2rows: [], v2provider: null, at: 0 };
function v1ToV2RowCohere(m) {
  const row = v1ToV2Row("cohere", m);
  // keep Cohere's own AI SDK package; upstream url is "" (provider default baseURL)
  row.api = { id: m.id, type: "aisdk", package: (m.api && m.api.npm) || "@ai-sdk/cohere", url: (m.api && m.api.url) || "" };
  return row;
}
async function refreshCohereCache() {
  try {
    const r = await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}/provider`);
    if (!r.ok) return;
    const data = await r.json();
    const ch = (data.all || []).find((p) => p.id === "cohere");
    if (!ch) return;
    const models = {};
    for (const [id, m] of Object.entries(ch.models || {})) if (keepV1Model("cohere", m)) models[id] = freshenReleaseDate("cohere", m);
    CH_CACHE = {
      v1provider: { ...ch, models },
      v2rows: Object.values(models).map(v1ToV2RowCohere),
      v2provider: { id: "cohere", name: ch.name || "Cohere", api: { type: "aisdk", package: "@ai-sdk/cohere", url: "https://api.cohere.com/compatibility/v1" }, request: { headers: {}, body: {} } },
      at: Date.now(),
    };
    console.log(`✅ Cohere free catalog cached (${CH_CACHE.v2rows.length} models)`);
  } catch (e) {
    console.error("⚠️ cohere catalog refresh failed:", e.message);
  }
}
function pruneKeys(obj, ids) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return obj;
  return Object.fromEntries(Object.entries(obj).filter(([k]) => ids.has(k)));
}
// "provider/model" refs must point at a model the filtered catalog actually contains,
// otherwise the UI shows a blank model with an empty picker.
function allowedModelRef(ref) {
  if (typeof ref !== "string") return ref;
  const [providerID, ...rest] = ref.split("/");
  const id = rest.join("/");
  if (providerID === "opencode" && /-free$/.test(id)) return ref;
  if (providerID === "openrouter" && /:free$/.test(id)) return ref;
  if (providerID === "groq" && GROQ_FREE_MODELS.has(id)) return ref;
  if (providerID === "cerebras" && CEREBRAS_FREE_MODELS.has(id)) return ref;
  if (providerID === "cohere" && COHERE_FREE_MODELS.has(id)) return ref;
  return DEFAULT_FREE_MODEL;
}
function filterApiJson(path, data) {
  if (!data || typeof data !== "object") return null;
  // v2 model catalog -> the dropdown source. Keep free opencode + free openrouter + allowlisted groq/cerebras.
  if (path === "/api/model" && Array.isArray(data.data)) {
    const kept = data.data.filter(keepV2Model);
    const seen = new Set(kept.map((m) => m.providerID + "/" + m.id));
    for (const m of OR_CACHE.v2rows) if (!seen.has(m.providerID + "/" + m.id)) kept.push(m);
    for (const m of GQ_CACHE.v2rows) if (!seen.has(m.providerID + "/" + m.id)) kept.push(m);
    for (const m of CB_CACHE.v2rows) if (!seen.has(m.providerID + "/" + m.id)) kept.push(m);
    for (const m of CH_CACHE.v2rows) if (!seen.has(m.providerID + "/" + m.id)) kept.push(m);
    return { ...data, data: kept };
  }
  // v2 provider list -> dropdown grouping. Keep the allowed providers.
  if (path === "/api/provider" && Array.isArray(data.data)) {
    const kept = data.data.filter((p) => FREE_PROVIDERS.includes(p?.id));
    if (OR_CACHE.v2provider && !kept.some((p) => p.id === "openrouter")) kept.push(OR_CACHE.v2provider);
    if (GQ_CACHE.v2provider && !kept.some((p) => p.id === "groq")) kept.push(GQ_CACHE.v2provider);
    if (CB_CACHE.v2provider && !kept.some((p) => p.id === "cerebras")) kept.push(CB_CACHE.v2provider);
    if (CH_CACHE.v2provider && !kept.some((p) => p.id === "cohere")) kept.push(CH_CACHE.v2provider);
    return { ...data, data: kept };
  }
  // v1 provider catalog (huge) -> keep allowed providers, free models only.
  // Serve groq/cerebras from background caches so advertised release dates pass
  // the web UI's recency visibility rule (see RECENCY_DAYS_AGO).
  if (path === "/provider" && Array.isArray(data.all)) {
    const all = [];
    for (const p of data.all) {
      if (!FREE_PROVIDERS.includes(p?.id)) continue;
      if (p.id === "openrouter" && OR_CACHE.v1provider) { all.push(OR_CACHE.v1provider); continue; }
      if (p.id === "groq" && GQ_CACHE.v1provider) { all.push(GQ_CACHE.v1provider); continue; }
      if (p.id === "cerebras" && CB_CACHE.v1provider) { all.push(CB_CACHE.v1provider); continue; }
      if (p.id === "cohere" && CH_CACHE.v1provider) { all.push(CH_CACHE.v1provider); continue; }
      const models = {};
      for (const [id, m] of Object.entries(p.models || {})) if (keepV1Model(p.id, m)) models[id] = m;
      all.push({ ...p, models });
    }
    const ids = new Set(all.map((p) => p.id));
    // Point defaults at models the filtered catalog actually contains.
    const def = {};
    for (const p of all) {
      const mids = Object.keys(p.models || {});
      const prev = data.default?.[p.id];
      def[p.id] = mids.includes(prev) ? prev : (mids[0] || DEFAULT_FREE_MODEL.split("/")[1]);
    }
    return { ...data, all, default: def, connected: Array.isArray(data.connected) ? data.connected.filter((id) => ids.has(id)) : data.connected };
  }
  // configured providers -> keep the allowed providers, free models only.
  // Serve groq/cerebras from background caches (recency-fixed dates).
  if (path === "/config/providers" && Array.isArray(data.providers)) {
    const providers = [];
    for (const p of data.providers) {
      if (!FREE_PROVIDERS.includes(p?.id)) continue;
      if (p.id === "groq" && GQ_CACHE.v1provider) { providers.push({ ...p, models: GQ_CACHE.v1provider.models }); continue; }
      if (p.id === "cerebras" && CB_CACHE.v1provider) { providers.push({ ...p, models: CB_CACHE.v1provider.models }); continue; }
      if (p.id === "cohere" && CH_CACHE.v1provider) { providers.push({ ...p, models: CH_CACHE.v1provider.models }); continue; }
      const models = {};
      for (const [id, m] of Object.entries(p.models || {})) if (keepV1Model(p.id, m)) models[id] = m;
      providers.push({ ...p, models });
    }
    const ids = new Set(providers.map((p) => p.id));
    const cdef = {};
    for (const p of providers) {
      const mids = Object.keys(p.models || {});
      const prev = data.default?.[p.id];
      if (mids.includes(prev)) cdef[p.id] = prev;
      else if (mids[0]) cdef[p.id] = mids[0];
    }
    return { ...data, providers, default: cdef };
  }
  // effective config -> point the default model at an allowed free model.
  if (path === "/config" && typeof data.model === "string") {
    const out = { ...data, model: allowedModelRef(data.model) };
    if (typeof data.small_model === "string") out.small_model = allowedModelRef(data.small_model);
    if (data.default && typeof data.default === "object") {
      const d = { ...data.default };
      if (typeof d.model === "string") d.model = allowedModelRef(d.model);
      out.default = d;
    }
    return out;
  }
  return null;
}

const app = express();

app.get("/favicon-rk.svg", (_q, r) => {
  r.type("image/svg+xml").send(RK_FAVICON_SVG);
});

app.use((req, res) => {
  // v2 UI -> v1 server API translation (paths + body shapes differ between versions)
  let upPath = req.originalUrl;
  if (upPath === "/api/project" || upPath.startsWith("/api/project?") || upPath.startsWith("/api/project/")) upPath = "/project" + upPath.slice("/api/project".length);
  else if (req.method === "DELETE" && /^\/api\/session\/[^/]+$/.test(req.path)) upPath = upPath.slice("/api".length);
  if (!req.path.startsWith("/assets/") && !req.path.endsWith(".js") && !req.path.endsWith(".css") && req.path !== "/favicon-rk.svg") {
    fs.promises.appendFile("/tmp/rk-proxy-access.log", `${new Date().toISOString()} ${req.method} ${req.originalUrl} -> ${upPath}\n`).catch(() => {});
  }

  // v2 sends model:{modelID,providerID}, v1 server needs model:{id,providerID} - deep rename
  const needsBodyFix = req.path.startsWith("/api/") && ["POST", "PUT", "PATCH"].includes(req.method) && String(req.headers["content-type"] || "").includes("json");
  const handleUpstream = (proxyRes) => {
    const ct0 = String(proxyRes.headers["content-type"] || "");
    // Brand ONLY app assets (html/js/css/manifest). Everything else byte-identical stream.
    const needsBrand = ct0.includes("text/html") || ct0.includes("javascript") || ct0.includes("text/css") || req.path.endsWith(".webmanifest");
    // RK catalog policy: shrink model/provider JSON so the dropdown only offers free models.
    const needsApiFilter = !needsBrand && ct0.includes("application/json") && API_FILTER_PATHS.includes(req.path) && req.method === "GET";
    if (!needsBrand && !needsApiFilter) {
      const headers = { ...proxyRes.headers };
      delete headers["content-length"];
      res.writeHead(proxyRes.statusCode || 200, headers);
      proxyRes.pipe(res);
      return;
    }
    const ct = proxyRes.headers["content-type"] || "";
    const chunks = [];
    proxyRes.on("data", (c) => chunks.push(c));
    proxyRes.on("end", () => {
      const buf = Buffer.concat(chunks);
      const headers = { ...proxyRes.headers };
      delete headers["content-length"];
      delete headers["content-encoding"];
      if (needsApiFilter) {
        let body;
        try {
          const data = JSON.parse(buf.toString("utf-8"));
          body = JSON.stringify(filterApiJson(req.path, data) || data);
        } catch { body = buf.toString("utf-8"); }
        res.writeHead(proxyRes.statusCode || 200, { ...headers, "content-type": "application/json", "content-length": Buffer.byteLength(body), "cache-control": "no-store" });
        return res.end(body);
      }
      if (isText(ct)) {
        const mode = ct.includes("text/html") ? "html" : req.path.endsWith(".webmanifest") ? "manifest" : "js";
        const raw = buf.toString("utf-8");
        let body = mode === "js" && !JS_SAFE ? raw : rebrand(raw, mode);
        if (ct.includes("text/html")) {
          body = body
            .split("/favicon-v3.svg").join("/favicon-rk.svg")
            .split("/favicon-96x96-v3.png").join("/favicon-rk.svg")
            .split("/favicon-v3.ico").join("/favicon-rk.svg")
            .split("/apple-touch-icon-v3.png").join("/favicon-rk.svg");
          body = body.replace("</head>", `<style id="rk-theme">${RK_THEME_CSS}</style>\n<link rel="icon" type="image/svg+xml" href="/favicon-rk.svg">\n</head>`);
        }
        res.writeHead(proxyRes.statusCode || 200, { ...headers, "content-length": Buffer.byteLength(body), "cache-control": "no-store" });
          return res.end(body);
      }
      res.writeHead(proxyRes.statusCode || 200, headers);
      res.end(buf);
    });
  };
  const sendProxy = (bodyBuf) => {
    const headers = { ...req.headers, host: `${UPSTREAM}:${UPSTREAM_PORT}` };
    // Force identity encoding: this proxy buffers + rewrites bodies, and Node's
    // http client does not auto-decompress. Without this, gzipped upstream
    // bytes would be served to the browser as (broken) JSON/JS.
    headers["accept-encoding"] = "identity";
    if (bodyBuf) {
      headers["content-length"] = Buffer.byteLength(bodyBuf);
      delete headers["transfer-encoding"];
    }
    const proxyReq = http.request({ host: UPSTREAM, port: UPSTREAM_PORT, path: upPath, method: req.method, headers }, handleUpstream);
    proxyReq.on("error", (e) => {
      if (!res.headersSent) res.status(502).send("Upstream opencode web down: " + e.message + " (start: opencode web --port 4096)");
      else try { res.end(); } catch {}
    });
    if (bodyBuf) proxyReq.end(bodyBuf);
    else req.pipe(proxyReq);
  };

  if (needsBodyFix) {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      try {
        const data = JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}");
        // v2 UI sends prompt fields flat {text,files,agents,...}, v1 server needs {prompt:{text,files,agents}}
        if (/^\/api\/session\/[^/]+\/prompt$/.test(req.path) && data && typeof data === "object" && !data.prompt && typeof data.text === "string") {
          const { text, files, agents, id, delivery, resume } = data;
          const wrapped = {};
          if (id !== undefined) wrapped.id = id;
          wrapped.prompt = { text };
          if (files !== undefined) wrapped.prompt.files = files;
          if (agents !== undefined) wrapped.prompt.agents = agents;
          if (delivery !== undefined) wrapped.delivery = delivery;
          if (resume !== undefined) wrapped.resume = resume;
          for (const k of ["prompt", "delivery", "resume", "id"]) if (wrapped[k] === undefined) delete wrapped[k];
          Object.keys(data).forEach((k) => delete data[k]);
          Object.assign(data, wrapped);
        }
        const fix = (o) => {
          if (Array.isArray(o)) return o.map(fix);
          if (o && typeof o === "object") {
            const out = {};
            for (const [k, v] of Object.entries(o)) out[k === "modelID" ? "id" : k] = fix(v);
            return out;
          }
          return o;
        };
        sendProxy(Buffer.from(JSON.stringify(fix(data))));
      } catch { sendProxy(Buffer.concat(chunks)); }
    });
    req.on("error", () => { try { res.end(); } catch {} });
    return;
  }

  sendProxy(null);
});

// Startup self-test: transform upstream bundle + syntax-check as ESM. Fallback to original on failure.
async function selfTest() {
  try {
    const html = await (await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}/`)).text();
    const m = html.match(/src="(\/assets\/index-[^"]+\.js)"/);
    if (!m) return;
    const js = await (await fetch(`http://${UPSTREAM}:${UPSTREAM_PORT}${m[1]}`)).text();
    const tmp = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "rksafe-")), "bundle.mjs");
    fs.writeFileSync(tmp, rebrand(js, "js"));
    execFileSync(process.execPath, ["--check", tmp], { stdio: "pipe" });
    console.log("✅ JS rebrand syntax-checked OK");
  } catch (e) {
    JS_SAFE = false;
    const msg = e.stderr?.toString().split("\n").slice(0, 3).join(" | ") || e.message;
    console.error("⚠️ JS rebrand failed check, serving original bundle:", msg);
  }
}
await selfTest();
await refreshOpenRouterCache();
await refreshGroqCache();
await refreshCerebrasCache();
await refreshCohereCache();
setInterval(refreshOpenRouterCache, 60000);
setInterval(refreshGroqCache, 60000);
setInterval(refreshCerebrasCache, 60000);
setInterval(refreshCohereCache, 60000);

const server = app.listen(PORT, "127.0.0.1", () => console.log(`✅ ${BRAND} UI on http://localhost:${PORT} (proxying opencode web :4096)`));

// Raw TCP forward for WebSocket upgrades (terminal + realtime) - express can't handle these
server.on("upgrade", (req, socket, head) => {
  const up = net.connect(UPSTREAM_PORT, UPSTREAM, () => {
    let raw = `${req.method} ${req.url} HTTP/1.1\r\n`;
    for (const [k, v] of Object.entries(req.headers)) raw += `${k}: ${Array.isArray(v) ? v.join(", ") : v}\r\n`;
    raw += `host: ${UPSTREAM}:${UPSTREAM_PORT}\r\n\r\n`;
    up.write(raw);
    if (head && head.length) up.write(head);
    socket.pipe(up);
    up.pipe(socket);
  });
  const kill = () => { try { socket.destroy(); } catch {} try { up.destroy(); } catch {} };
  up.on("error", kill);
  socket.on("error", kill);
});
