export const API =
  process.env.NEXT_PUBLIC_PAM_API || "http://127.0.0.1:8101";
export const TOKEN = () => process.env.NEXT_PUBLIC_PAM_TOKEN || "";
// Hosted public demo: NEXT_PUBLIC_DEMO_TOKEN is bundled into the browser JS, so anyone can read it.
// It only keeps casual crawlers out; the backend's per-IP rate limit and daily cap are the real protection.
export const DEMO_TOKEN = () => process.env.NEXT_PUBLIC_DEMO_TOKEN || "";
export const demoHeaders = (): Record<string, string> =>
  DEMO_TOKEN() ? { "X-Demo-Token": DEMO_TOKEN() } : {};
/** Backend URL for <img>/<a> links, which cannot send headers: the token rides in the query string. */
export const apiUrl = (path: string) =>
  `${API}${path}${DEMO_TOKEN() ? `${path.includes("?") ? "&" : "?"}demo_token=${encodeURIComponent(DEMO_TOKEN())}` : ""}`;
export const authHeaders = () => ({
  "Content-Type": "application/json",
  "X-PAM-Token": TOKEN(),
  ...demoHeaders(),
});

export async function apiGet<T>(path: string): Promise<T> {
  const r = await fetch(`${API}${path}`, { headers: demoHeaders() });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json() as Promise<T>;
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json() as Promise<T>;
}

export async function apiDelete<T>(path: string): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method: "DELETE",
    headers: { "X-PAM-Token": TOKEN(), ...demoHeaders() },
  });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json() as Promise<T>;
}

export async function uploadImage(file: File): Promise<{ file_id: string; name: string }> {
  const fd = new FormData();
  fd.append("f", file);
  const r = await fetch(`${API}/api/upload`, {
    method: "POST",
    headers: { "X-PAM-Token": TOKEN(), ...demoHeaders() },
    body: fd,
  });
  const d = await r.json();
  if (!d.ok) throw new Error(d.error || "upload failed");
  return { file_id: d.file_id as string, name: d.name as string };
}

export async function apiPatch<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method: "PATCH",
    headers: authHeaders(),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json() as Promise<T>;
}
