// Thin API client. Mock SSO: the selected actor id travels in X-Actor-Id.
let actor = localStorageGet("pragmati.actor") || "u_linh";

function localStorageGet(k: string): string | null {
  try { return window.localStorage.getItem(k); } catch { return null; }
}
export function setActor(a: string) {
  actor = a;
  try { window.localStorage.setItem("pragmati.actor", a); } catch { /* ignore */ }
}
export function getActor() { return actor; }

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public data: any = null) { super(message); }
}

async function req<T>(method: string, path: string, body?: unknown, headers: Record<string, string> = {},
                      useActor = true): Promise<T> {
  const h: Record<string, string> = { ...headers };
  if (useActor) h["X-Actor-Id"] = actor;
  let payload: BodyInit | undefined;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) { h["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const r = await fetch("/api/v2" + path, { method, headers: h, body: payload });
  const text = await r.text();
  const data = text ? JSON.parse(text) : null;
  if (!r.ok) throw new ApiError(r.status, data?.error_code || "ERR", data?.message || r.statusText, data);
  return data as T;
}

export const api = {
  get: <T,>(p: string) => req<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => req<T>("POST", p, b ?? {}),
  patch: <T,>(p: string, b: unknown) => req<T>("PATCH", p, b),
  upload: <T,>(p: string, fd: FormData) => req<T>("POST", p, fd),
  guestGet: <T,>(p: string) => req<T>("GET", p, undefined, {}, false),
  guestPost: <T,>(p: string, b: unknown) => req<T>("POST", p, b, {}, false),
  ui: (event_name: string, ui_trigger: string, properties: Record<string, unknown> = {}) =>
    req("POST", "/telemetry/ui", { event_name, ui_trigger, properties }).catch(() => undefined),
};

export function sse(path: string, onMsg: (d: any) => void): () => void {
  const sep = path.includes("?") ? "&" : "?";
  const es = new EventSource(`/api/v2${path}${sep}actor=${encodeURIComponent(actor)}`);
  es.onmessage = (e) => onMsg(JSON.parse(e.data));
  return () => es.close();
}

export type Session = {
  tenant_id: string; tenant_mode: "hcm_coupled" | "standalone"; actor_id: string; actor_role: string;
  client_pod_id: string | null; exec_comp_authorized: boolean; tenant_name: string; settings: { cost_guard?: string }; display_name: string;
  has_paid_seat: boolean; llm_outage_simulated: boolean; circuit_open: boolean;
};
