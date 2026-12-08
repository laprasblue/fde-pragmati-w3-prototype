import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, getActor, Session, sse } from "./api";
import type { Req } from "./App";

type Row = { application_id: string; candidate_id: string; full_name: string; status: string; status_source: string | null;
  score: number | null; band: string | null; ai_suggestion: string | null; legacy_score_4096: number | null;
  pages_total: number | null; pages_parsed: number | null; chars_parsed: number | null; partial_extraction: boolean | null;
  years_exp: number | null; extraction_cache_hit: boolean | null; score_cache_hit: boolean | null; fallback: boolean | null;
  injection_flag: boolean | null; error: string | null; cost_usd: number | null; doc_id: string; total_rows: number };
type Run = { run_id: string; total: number; done: number; failed: number; status: string; cost_usd: string | number;
  extraction_cache_hits: number; score_cache_hits: number; fallback_used: boolean; ack_ms: number | null; created_at: string };

const BAND_LABEL: Record<string, string> = { A: "Strong criteria match", B: "Partial match — verify gaps",
  C: "Low alignment — hold", D: "Manual review required" };
const REJECT_CODES = ["SKILL_GAP", "EXPERIENCE_GAP", "LOCATION", "SALARY_MISMATCH", "DUPLICATE", "WITHDRAWN", "OTHER"];

export default function ScreeningTab({ req, session, onChange }: { req: Req; session: Session; onChange: () => void }) {
  const [rows, setRows] = useState<Row[]>([]);
  const [offset, setOffset] = useState(0);
  const [runs, setRuns] = useState<Run[]>([]);
  const [live, setLive] = useState<Run | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [bandFilter, setBandFilter] = useState<string[]>(["A", "B", "C", "D"]);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [detailReq, setDetailReq] = useState<any>(null);
  const [editJd, setEditJd] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const stop = useRef<() => void>();

  const load = () => {
    api.get<Row[]>(`/requisitions/${req.requisition_id}/applications?offset=${offset}&limit=50`).then(setRows).catch(() => setRows([]));
    api.get<Run[]>(`/requisitions/${req.requisition_id}/runs`).then(setRuns);
    api.get<any>(`/requisitions/${req.requisition_id}`).then((d) => setDetailReq(d.requisition)).catch(() => undefined);
  };
  useEffect(() => { setSel(null); setLive(null); setMsg(null); setErr(null); load(); return () => stop.current?.(); },
    [req.requisition_id, offset]); // eslint-disable-line

  function follow(runId: string) {
    stop.current?.();
    stop.current = sse(`/screening-runs/${runId}/stream`, (s: Run) => {
      setLive(s);
      if ((s.done + s.failed) % 5 === 0 || s.status === "DONE") load();
      if (s.status === "DONE") { load(); onChange(); }
    });
  }
  async function upload(files: FileList | null) {
    if (!files?.length) return;
    setErr(null);
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append("files", f));
    try {
      const r = await api.upload<any>(`/requisitions/${req.requisition_id}/cvs`, fd);
      setMsg(`${r.message} HTTP 202 in ${r.ack_ms} ms.` + (r.duplicates_merged ? ` ${r.duplicates_merged} duplicate CV merged.` : ""));
      follow(r.run_id);
    } catch (e) { setErr((e as ApiError).message); }
  }
  async function rerun() {
    setErr(null);
    try {
      const r = await api.post<any>(`/requisitions/${req.requisition_id}/screening-runs`);
      setMsg(`${r.message} HTTP 202 in ${r.ack_ms} ms.`);
      follow(r.run_id);
    } catch (e) { setErr((e as ApiError).message); }
  }
  async function acceptA() {
    const r = await api.post<{ accepted: number }>(`/requisitions/${req.requisition_id}/accept-band-a`);
    setMsg(`${r.accepted} Band A candidates moved to PASS (recruiter-confirmed, audited).`); load();
  }
  async function outage(on: boolean) {
    await api.post("/admin/simulate-llm-outage", { on }); onChange();
    setMsg(on ? "LLM provider outage simulated. Next fresh CVs use the deterministic fallback after the breaker opens." : "Provider restored, breaker reset.");
  }

  const filtered = useMemo(() => rows.filter((r) => (!r.band || bandFilter.includes(r.band)) &&
    (statusFilter === "ALL" || r.status === statusFilter)), [rows, bandFilter, statusFilter]);
  function toggleBand(b: string) {
    const nb = bandFilter.includes(b) ? bandFilter.filter((x) => x !== b) : [...bandFilter, b];
    setBandFilter(nb);
    api.ui("ui.filter_changed", "ScreeningTable.bandFilter", { bands: nb.join(""), ai_calls: 0 });
  }

  const last = live || runs[0];
  const total = rows[0]?.total_rows ?? 0;
  const counts = rows.reduce<Record<string, number>>((m, r) => { if (r.band) m[r.band] = (m[r.band] || 0) + 1; return m; }, {});

  if (req.status !== "OPEN") return <div className="note">This requisition is {req.status}. Screening opens after the approval quorum.</div>;

  return (
    <>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3>ATS-AsyncBatchDrawer</h3>
          <div className="row">
            <input ref={fileRef} type="file" accept="application/pdf" multiple hidden onChange={(e) => upload(e.target.files)} />
            <button onClick={() => fileRef.current?.click()}>Upload CVs (PDF, up to 150)</button>
            <button className="primary" onClick={rerun}>Run screening on all CVs</button>
            <button onClick={acceptA}>Confirm Band A → PASS</button>
          </div>
        </div>
        {detailReq && (
          <div className="small muted" style={{ marginTop: 6 }}>
            JD: <b>{detailReq.job_title}</b> · skills {detailReq.required_skills.join(", ")} · min {detailReq.min_years} yrs
            {" "}<a href="#" onClick={(e) => { e.preventDefault(); setEditJd(!editJd); }}>edit</a>
          </div>
        )}
        {editJd && detailReq && <JdEditor req={detailReq} onSaved={() => { setEditJd(false); load(); setMsg("JD saved. Re-run: unchanged CVs reuse cached extraction ($0)."); }} />}
        {last && (
          <div style={{ marginTop: 10 }}>
            <div className="row small">
              <span>{last.run_id}</span>
              <span className={"pill " + (last.status === "DONE" ? "ok" : "warn")}>{last.status}</span>
              <span>{last.done + last.failed}/{last.total} CVs</span>
              {last.failed > 0 && <span className="pill bad">{last.failed} unreadable</span>}
              <span className="pill">ACK {last.ack_ms ?? "–"} ms (HTTP 202)</span>
              <span className="pill">extraction cache {last.extraction_cache_hits}/{last.total}</span>
              <span className="pill">score cache {last.score_cache_hits}/{last.total}</span>
              <span className={"pill " + (Number(last.cost_usd) / Math.max(last.total, 1) <= 0.08 ? "ok" : "bad")}
                    title="FinOps-CostGuardPill">${Number(last.cost_usd).toFixed(3)} · ${(Number(last.cost_usd) / Math.max(last.total, 1)).toFixed(4)}/eval (budget $0.08)</span>
              {last.fallback_used && <span className="pill bad">fallback used</span>}
            </div>
            <div className="bar" style={{ marginTop: 6 }}><div style={{ width: `${((last.done + last.failed) / Math.max(last.total, 1)) * 100}%` }} /></div>
          </div>
        )}
        {msg && <div className="note small">{msg}</div>}
        {err && <div className="err">{err}</div>}
        <div className="row small" style={{ marginTop: 8 }}>
          <span className="muted">Demo:</span>
          {session.llm_outage_simulated
            ? <button onClick={() => outage(false)}>Restore LLM provider</button>
            : <button onClick={() => outage(true)}>Simulate LLM outage</button>}
        </div>
      </div>

      <div className="split">
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div className="row small">
              {["A", "B", "C", "D"].map((b) => (
                <label key={b} className="row" style={{ margin: 0, gap: 4 }}>
                  <input type="checkbox" checked={bandFilter.includes(b)} onChange={() => toggleBand(b)} />
                  <span className={"band " + b}>{b}</span><span className="muted">{counts[b] || 0}</span>
                </label>))}
              <select value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); api.ui("ui.filter_changed", "ScreeningTable.statusFilter", { status: e.target.value, ai_calls: 0 }); }}>
                {["ALL", "NEW", "PASS", "HOLD", "REJECT"].map((s) => <option key={s}>{s}</option>)}
              </select>
              <span className="muted">Filters run in the browser: 0 AI calls.</span>
            </div>
            <div className="row small">
              <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>‹</button>
              <span>{total ? `${offset + 1}–${Math.min(offset + 50, total)} of ${total}` : "0"}</span>
              <button disabled={offset + 50 >= total} onClick={() => setOffset(offset + 50)}>›</button>
            </div>
          </div>
          <table style={{ marginTop: 8 }}>
            <thead><tr><th>Candidate</th><th>Band</th><th>Score</th><th title="Old pipeline: first 4,096 chars only">Legacy 4096</th>
              <th>Parsed</th><th>AI suggests</th><th>Status</th><th></th></tr></thead>
            <tbody>
              {filtered.map((r) => (
                <tr key={r.application_id} className={"clickable " + (sel === r.application_id ? "sel" : "")} onClick={() => setSel(r.application_id)}>
                  <td>{r.full_name}</td>
                  <td>{r.band ? <span className={"band " + r.band}>{r.band}</span> : <span className="muted small">queued</span>}</td>
                  <td>{r.score != null ? Number(r.score).toFixed(2) : "–"}</td>
                  <td className="muted">{r.legacy_score_4096 != null ? Number(r.legacy_score_4096).toFixed(2) : "–"}</td>
                  <td className="small">{r.error ? <span className="pill bad">unreadable</span> : r.pages_total != null ? (
                    <span className={"pill " + (r.partial_extraction ? "warn" : "ok")} title="CV-INGEST-BADGE">
                      {r.pages_parsed}/{r.pages_total} pages</span>) : ""}</td>
                  <td className="small">{r.ai_suggestion ?? ""}</td>
                  <td><span className={"status " + r.status}>{r.status}</span>{r.status_source === "RECRUITER_OVERRIDE" && <span className="small muted"> (override)</span>}</td>
                  <td className="small">{r.extraction_cache_hit && "⚡"}{r.fallback && " ⛑"}{r.injection_flag && " ⚠"}</td>
                </tr>))}
            </tbody>
          </table>
          <div className="small muted" style={{ marginTop: 6 }}>⚡ cached extraction ($0) · ⛑ deterministic fallback · ⚠ instruction text found in CV and ignored · max 50 rows per page (VDI budget)</div>
        </div>
        <div>{sel ? <EvidenceCard appId={sel} onChanged={load} /> : <div className="card muted">Select a candidate to see the evidence card.</div>}
          <PoolSearch session={session} />
        </div>
      </div>
    </>
  );
}

function JdEditor({ req, onSaved }: { req: any; onSaved: () => void }) {
  const [title, setTitle] = useState(req.job_title);
  const [skills, setSkills] = useState(req.required_skills.join(", "));
  const [years, setYears] = useState(Number(req.min_years));
  return (
    <div className="row" style={{ marginTop: 6 }}>
      <input style={{ flex: 2 }} value={title} onChange={(e) => setTitle(e.target.value)} />
      <input style={{ flex: 3 }} value={skills} onChange={(e) => setSkills(e.target.value)} />
      <input type="number" style={{ width: 70 }} value={years} onChange={(e) => setYears(Number(e.target.value))} />
      <button onClick={async () => { await api.patch(`/requisitions/${req.requisition_id}`, { job_title: title,
        required_skills: skills.split(",").map((s: string) => s.trim()).filter(Boolean), min_years: years }); onSaved(); }}>Save JD</button>
    </div>
  );
}

function EvidenceCard({ appId, onChanged }: { appId: string; onChanged: () => void }) {
  const [d, setD] = useState<any>(null);
  const [modal, setModal] = useState<null | "PASS" | "HOLD" | "REJECT">(null);
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const load = () => api.get<any>(`/applications/${appId}`).then(setD);
  useEffect(() => { load(); setModal(null); }, [appId]); // eslint-disable-line
  if (!d) return <div className="card">Loading…</div>;
  const a = d.application, e = d.evaluation;
  const isOverride = (s: string) => (s === "PASS" && ["C", "D"].includes(e?.band)) || (s === "REJECT" && ["A", "B"].includes(e?.band));

  async function save() {
    setErr(null);
    try {
      await api.post(`/applications/${appId}/status`, { status: modal, reason: reason || null, reason_code: code || null });
      setModal(null); setReason(""); setCode(""); load(); onChanged();
    } catch (x) { setErr((x as ApiError).message); }
  }
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>AI-EvidenceCard</h3>
        <a className="small" href={`/api/v2/documents/${a.doc_id}`} onClick={(ev) => { ev.preventDefault();
          fetch(`/api/v2/documents/${a.doc_id}`, { headers: { "X-Actor-Id": getActor() } })
            .then((r) => r.blob()).then((b) => window.open(URL.createObjectURL(b))); }}>Open original PDF</a>
      </div>
      <div style={{ margin: "6px 0" }}><b>{a.full_name}</b> · <span className={"status " + a.status}>{a.status}</span>
        {a.status_source && <span className="small muted"> · {a.status_source}</span>}</div>
      {e ? (<>
        <div className="row">
          <span className={"band " + e.band}>{e.band}</span><span className="small">{BAND_LABEL[e.band]}</span>
          {e.score != null && <span className="small">Skill coverage {Number(e.score).toFixed(2)}</span>}
          <span className="small muted">legacy 4096: {e.legacy_score_4096 != null ? Number(e.legacy_score_4096).toFixed(2) : "–"}</span>
        </div>
        <div className="row small" style={{ marginTop: 6 }}>
          {e.pages_total != null && <span className={"pill " + (e.partial_extraction ? "warn" : "ok")}>Parsed {e.pages_parsed}/{e.pages_total} pages ({e.chars_parsed} chars)</span>}
          <span className="pill ok">PII redacted pre-inference ({e.pii_redacted_count})</span>
          <span className="pill">🔒 tenant + pod + tier verified</span>
          {e.fallback && <span className="pill bad">DETERMINISTIC_FALLBACK_ACTIVE — PENDING_HITL_VERIFICATION</span>}
          {e.injection_flag && <span className="pill warn">Untrusted instruction text in CV ignored</span>}
        </div>
        {e.partial_extraction && <div className="err small">Partial Extraction: some pages have no text layer (scan). Open the original PDF before deciding.</div>}
        {e.error && <div className="err small">File could not be read ({e.error}). Manual review required.</div>}
        <div style={{ marginTop: 8 }}>
          {e.citations.map((c: any) => (
            <div key={c.skill} className="cite"><b>{c.skill}</b> — page {c.page}, offset {c.offset}<br /><span className="muted">“…{c.snippet}…”</span></div>))}
          {e.missing.map((m: string) => <div key={m} className="miss">Missing evidence: <b>{m}</b></div>)}
          {e.years_exp != null && <div className="small muted">Experience detected: {Number(e.years_exp)} years</div>}
        </div>
        <div className="small muted" style={{ marginTop: 6 }}>AI suggests <b>{e.ai_suggestion}</b>. The recruiter makes the final call; the AI never rejects.</div>
      </>) : <div className="muted small">Not screened yet.</div>}
      <div className="row" style={{ marginTop: 10 }}>
        {(["PASS", "HOLD", "REJECT"] as const).map((s) => (
          <button key={s} className={s === "PASS" ? "primary" : s === "REJECT" ? "danger" : ""} onClick={() => { setModal(s); setErr(null); }}>{s}</button>))}
      </div>
      {d.history.length > 0 && (
        <div style={{ marginTop: 10 }}><div className="small muted">History</div>
          {d.history.map((h: any) => <div key={h.seq} className="small">{new Date(h.created_at).toLocaleString()} · {h.action} by {h.actor_id}
            {h.payload.override ? ` · override of band ${h.payload.ai_band}: “${h.payload.reason}”` : ""}{h.payload.reason_code ? ` · ${h.payload.reason_code}` : ""}</div>)}
        </div>)}
      {modal && (
        <div className="modal-bg" onClick={() => setModal(null)}>
          <div className="modal" onClick={(ev) => ev.stopPropagation()}>
            <h3>Set status: {modal}</h3>
            {isOverride(modal) && <div className="note small">This goes against the AI band ({e?.band}). A reason of at least 20 characters is required and is logged with your name.</div>}
            {modal === "REJECT" && (<><label>Reason code</label>
              <select value={code} onChange={(ev) => setCode(ev.target.value)}><option value="">— choose —</option>
                {REJECT_CODES.map((c) => <option key={c}>{c}</option>)}</select></>)}
            <label>Reason {isOverride(modal) ? "(required)" : "(optional)"}</label>
            <textarea value={reason} onChange={(ev) => setReason(ev.target.value)} />
            {err && <div className="err">{err}</div>}
            <div className="row" style={{ marginTop: 10 }}><button className="primary" onClick={save}>Save</button><button onClick={() => setModal(null)}>Cancel</button></div>
          </div>
        </div>)}
    </div>
  );
}

function PoolSearch({ session }: { session: Session }) {
  const [q, setQ] = useState(session.tenant_mode === "standalone" ? "Go gRPC payments architect Kafka" : "Treasury ALM Basel III salary");
  const [res, setRes] = useState<any>(null);
  return (
    <div className="card">
      <h3>Talent pool search (pgvector + RLS)</h3>
      <div className="row"><input style={{ flex: 1 }} value={q} onChange={(e) => setQ(e.target.value)} />
        <button onClick={() => api.post("/pool/search", { query: q }).then(setRes)}>Search</button></div>
      {res && (<>
        <div className="small muted" style={{ marginTop: 6 }}>🔒 {res.security_context.enforced_by} · tenant {res.security_context.tenant_id}
          {res.security_context.client_pod_id ? ` · pod ${res.security_context.client_pod_id}` : ""} · exec band {res.security_context.exec_comp_authorized ? "allowed" : "blocked"}</div>
        {res.chunks.map((c: any) => (
          <div key={c.chunk_id} className="small" style={{ borderBottom: "1px solid var(--line)", padding: "4px 0" }}>
            <span className="mono">{c.chunk_id}</span> · sim {Number(c.similarity).toFixed(2)}
            {c.client_pod_id && <span className="pill" style={{ marginLeft: 4 }}>{c.client_pod_id}</span>}
            {c.confidentiality_tier === "exec_band_L9" && <span className="pill bad" style={{ marginLeft: 4 }}>exec_band_L9</span>}
            <div className="muted">{c.chunk_text}</div></div>))}
      </>)}
    </div>
  );
}
