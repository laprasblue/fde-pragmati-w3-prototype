import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, getActor, Session, sse } from "./api";
import type { Req } from "./App";
import { Band, BAND_LABEL, Ingest, Time } from "./fmt";

type Row = { application_id: string; candidate_id: string; full_name: string; status: string; status_source: string | null;
  score: number | null; band: string | null; ai_suggestion: string | null; legacy_score_4096: number | null;
  pages_total: number | null; pages_parsed: number | null; chars_parsed: number | null; partial_extraction: boolean | null;
  ocr_pages: number | null; injection_flag: boolean | null; fallback: boolean | null; error: string | null; total_rows: number;
  source_type: string; bench_rolloff_date: string | null; global_lock_status: string; locked_by_my_pod: boolean; submittal_status: string | null };
type Run = { run_id: string; total: number; done: number; failed: number; status: string; cost_usd: string | number;
  extraction_cache_hits: number; score_cache_hits: number; fallback_used: boolean; ack_ms: number | null; created_at: string };
type Estimate = { total: number; cached: number; fresh: number; estimated_cost_usd: number; threshold_usd: number };

const REJECT_CODES = ["SKILL_GAP", "EXPERIENCE_GAP", "LOCATION", "SALARY_MISMATCH", "DUPLICATE", "WITHDRAWN", "OTHER"];
const STAGES: [string, string][] = [["SUBMITTED", "Submitted"], ["INTERVIEW_FINAL", "Final interview"],
  ["OFFER_ACCEPTED", "Offer accepted"], ["PLACED", "Placed"], ["WITHDRAWN", "Withdrawn"]];

export default function ScreeningTab({ req, session, onChange }: { req: Req; session: Session; onChange: () => void }) {
  const [rows, setRows] = useState<Row[]>([]);
  const [offset, setOffset] = useState(0);
  const [runs, setRuns] = useState<Run[]>([]);
  const [live, setLive] = useState<Run | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [bands, setBands] = useState<string[]>(["A", "B", "C", "D"]);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [jd, setJd] = useState<any>(null);
  const [editJd, setEditJd] = useState(false);
  const [guard, setGuard] = useState<{ est: Estimate; go: () => void } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const stop = useRef<() => void>();
  const pods = !!req.client_pod_id;

  const load = () => {
    api.get<Row[]>(`/requisitions/${req.requisition_id}/applications?offset=${offset}&limit=50`).then(setRows).catch(() => setRows([]));
    api.get<Run[]>(`/requisitions/${req.requisition_id}/runs`).then(setRuns).catch(() => setRuns([]));
    api.get<any>(`/requisitions/${req.requisition_id}`).then((d) => setJd(d.requisition)).catch(() => undefined);
  };
  useEffect(() => { setSel(null); setLive(null); setMsg(null); setErr(null); load(); return () => stop.current?.(); },
    [req.requisition_id, req.status, offset]); // eslint-disable-line

  function follow(runId: string) {
    stop.current?.();
    stop.current = sse(`/screening-runs/${runId}/stream`, (s: Run) => {
      setLive(s);
      if ((s.done + s.failed) % 5 === 0 || s.status === "DONE") load();
      if (s.status === "DONE") { load(); onChange(); }
    });
  }
  // One path for upload and re-run. The server decides whether this tenant must confirm the spend.
  async function start(call: (q: string) => Promise<any>, confirmed = false) {
    setErr(null); setGuard(null);
    try {
      const r = await call(confirmed ? "?confirm_spend=true" : "");
      setMsg(`${r.queued} CVs queued. Results stream in; you can leave this page.` + (r.duplicates_merged ? ` ${r.duplicates_merged} duplicate merged.` : ""));
      follow(r.run_id);
    } catch (e) {
      const x = e as ApiError;
      if (x.code === "ERR_COST_CONFIRM") setGuard({ est: x.data.estimate, go: () => start(call, true) });
      else setErr(x.message);
    }
  }
  function upload(files: FileList | null) {
    if (!files?.length) return;
    const list = Array.from(files);
    start((q) => { const fd = new FormData(); list.forEach((f) => fd.append("files", f)); return api.upload(`/requisitions/${req.requisition_id}/cvs${q}`, fd); });
    if (fileRef.current) fileRef.current.value = "";
  }
  const rerun = () => start((q) => api.post(`/requisitions/${req.requisition_id}/screening-runs${q}`));
  async function acceptA() {
    const r = await api.post<{ accepted: number }>(`/requisitions/${req.requisition_id}/accept-band-a`);
    setMsg(`${r.accepted} candidates moved to Pass, confirmed by you and logged.`); load();
  }
  async function outage(on: boolean) {
    await api.post("/admin/simulate-llm-outage", { on }); onChange();
    setMsg(on ? "AI provider outage simulated for this client only." : "AI provider restored.");
  }
  async function stage(r: Row, s: string) {
    setErr(null);
    try {
      const x = await api.post<any>(`/applications/${r.application_id}/submittal`, { stage: s });
      setMsg(x.erp?.length ? `${r.full_name} placed. ${x.competing_closed} competing pitch closed. Bench ERP: ${x.erp[0].result} in ${x.erp[0].latency_ms || "under 1"} ms.`
        : `${r.full_name}: ${STAGES.find((y) => y[0] === s)![1].toLowerCase()}.`);
    } catch (e) { setErr(`${r.full_name}: ${(e as ApiError).message}`); }
    load();
  }
  function toggle(b: string) {
    const nb = bands.includes(b) ? bands.filter((x) => x !== b) : [...bands, b];
    setBands(nb); api.ui("ui.filter_changed", "ScreeningTable.bandFilter", { bands: nb.join(""), ai_calls: 0 });
  }
  const shown = useMemo(() => rows.filter((r) => !r.band || bands.includes(r.band)), [rows, bands]);
  const last = live || runs[0];
  const total = rows[0]?.total_rows ?? 0;
  const counts = rows.reduce<Record<string, number>>((m, r) => { if (r.band) m[r.band] = (m[r.band] || 0) + 1; return m; }, {});

  if (req.status !== "OPEN") return <div className="note">Screening opens once both approvers have signed.</div>;
  return (
    <>
      <div className="card">
        <div className="row between">
          <h3>Screening batch</h3>
          <div className="row">
            <input ref={fileRef} type="file" accept="application/pdf" multiple hidden onChange={(e) => upload(e.target.files)} />
            <button onClick={() => fileRef.current?.click()}>Upload CVs</button>
            <button onClick={acceptA} disabled={!counts.A}>Confirm Band A as Pass</button>
            <button className="primary" onClick={rerun}>Run screening</button>
          </div>
        </div>
        {jd && <div className="small muted">Must have: {jd.required_skills.join(", ")}, {Number(jd.min_years)}+ years <button className="link small" onClick={() => setEditJd(!editJd)}>Edit</button></div>}
        {editJd && jd && <JdEditor req={jd} onSaved={(frozen) => { setEditJd(false); load(); if (frozen) onChange(); else rerun(); }} />}
        {last && (<>
          <div className="bar"><div style={{ width: `${((last.done + last.failed) / Math.max(last.total, 1)) * 100}%` }} /></div>
          <div className="num-strip">
            <div><b>{last.done + last.failed} / {last.total}</b>CVs processed{last.failed > 0 && `, ${last.failed} unreadable`}</div>
            <div><b>{last.extraction_cache_hits} / {last.total}</b>from cache</div>
            <div><b>${Number(last.cost_usd).toFixed(2)}</b>AI cost, this run</div>
            <div><b>${(Number(last.cost_usd) / Math.max(last.total, 1)).toFixed(4)}</b>per CV, limit $0.08</div>
            <div><b>{last.ack_ms ?? "–"} ms</b>to accept the batch</div>
          </div></>)}
        {msg && <div className="note">{msg}</div>}
        {err && <div className="err" role="alert">{err}</div>}
      </div>

      <div className="split">
        <div className="card flush">
          <div className="head row between">
            <div className="row">
              {["A", "B", "C", "D"].map((b) => (
                <button key={b} className={"chip " + (bands.includes(b) ? "on" : "")} title={BAND_LABEL[b]} onClick={() => toggle(b)}>Band {b} ({counts[b] || 0})</button>))}
              <span className="badge ok">Cached filter · $0.00</span>
            </div>
            {total > 50 && <div className="row small"><button className="sm" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</button>
              {offset + 1}–{Math.min(offset + 50, total)} of {total}<button className="sm" disabled={offset + 50 >= total} onClick={() => setOffset(offset + 50)}>Next</button></div>}
          </div>
          <div style={{ overflowX: "auto" }}><table>
            <thead><tr><th>Candidate</th><th>AI band</th><th className="right" title="Score when only the first 4,096 characters were read">Old score</th><th>CV extraction</th><th>Decision</th>{pods && <th>Pod submittal</th>}</tr></thead>
            <tbody>{shown.map((r) => {
              const rival = r.global_lock_status !== "AVAILABLE" && !r.locked_by_my_pod;
              return (
              <tr key={r.application_id} className={"clickable " + (sel === r.application_id ? "sel" : "")} onClick={() => setSel(r.application_id)}>
                <td className="nowrap"><b style={{ fontWeight: 500 }}>{r.full_name}</b>
                  {r.source_type === "internal_bench" && <span className="badge info" style={{ marginLeft: 6 }} title={`Rolls off ${r.bench_rolloff_date}`}>Bench</span>}
                  {r.injection_flag && <span className="badge warn" style={{ marginLeft: 6 }} title="Hidden instruction text found in this CV and removed before scoring">Hidden prompt</span>}</td>
                <td><Band band={r.band} score={r.score} short /></td>
                <td className="right muted">{r.legacy_score_4096 != null ? Number(r.legacy_score_4096).toFixed(2) : "–"}</td>
                <td><Ingest r={{ ...r, chars_parsed: null }} /></td>
                <td className="nowrap">{r.status === "NEW" ? <span className="muted">New</span> : r.status[0] + r.status.slice(1).toLowerCase()}</td>
                {pods && <td onClick={(e) => e.stopPropagation()} className="nowrap">
                  {rival && r.submittal_status !== "WITHDRAWN" && <span className="badge lock" title="Locked by another active delivery pod. Review in 48h.">Locked elsewhere</span>}
                  {rival && r.submittal_status === "WITHDRAWN" && <span className="badge">Placed elsewhere</span>}
                  {!rival && r.submittal_status !== "PLACED" && <select className="sm" aria-label={`Submittal stage for ${r.full_name}`} value={r.submittal_status || ""} onChange={(e) => stage(r, e.target.value)}>
                    <option value="" disabled>Not submitted</option>{STAGES.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>}
                  {r.submittal_status === "PLACED" && <span className="badge ok">Placed</span>}</td>}
              </tr>); })}</tbody>
          </table></div>
        </div>
        <div>{sel ? <EvidenceCard appId={sel} onChanged={load} /> : <div className="card muted">Select a candidate to see the evidence behind the band.</div>}
          <PoolSearch session={session} />
          <div className="card small row between"><span className="muted">Demo control</span>
            {session.llm_outage_simulated ? <button className="sm" onClick={() => outage(false)}>Restore AI provider</button>
              : <button className="sm" onClick={() => outage(true)}>Simulate AI outage</button>}</div>
        </div>
      </div>
      {guard && (
        <div className="modal-bg" role="dialog" aria-modal="true"><div className="modal cost">
          <header><h3>Confirm batch spend</h3></header>
          <div className="body">This batch is above the ${guard.est.threshold_usd.toFixed(2)} automatic limit.
            <dl className="kv"><dt>Already read (cached)</dt><dd className="num">{guard.est.cached} CVs, $0.00</dd>
              <dt>New to the AI</dt><dd className="num">{guard.est.fresh} CVs</dd>
              <dt>Cost at most</dt><dd className="num"><b>${guard.est.estimated_cost_usd.toFixed(2)}</b></dd></dl></div>
          <footer><button onClick={() => setGuard(null)}>Cancel</button><button className="primary" autoFocus onClick={guard.go}>Confirm ${guard.est.estimated_cost_usd.toFixed(2)}</button></footer>
        </div></div>)}
    </>
  );
}

function JdEditor({ req, onSaved }: { req: any; onSaved: (frozen: boolean) => void }) {
  const [skills, setSkills] = useState(req.required_skills.join(", "));
  const [years, setYears] = useState(Number(req.min_years));
  async function save() {
    const r = await api.patch<any>(`/requisitions/${req.requisition_id}`, { required_skills: skills.split(",").map((s: string) => s.trim()).filter(Boolean), min_years: years });
    onSaved(r.frozen);
  }
  return (
    <div className="row" style={{ marginTop: 6 }}>
      <input aria-label="Required skills" style={{ flex: 1 }} value={skills} onChange={(e) => setSkills(e.target.value)} />
      <input aria-label="Minimum years" type="number" style={{ width: 72 }} value={years} onChange={(e) => setYears(Number(e.target.value))} />
      <button onClick={save}>Save and re-score</button>
    </div>);
}

function EvidenceCard({ appId, onChanged }: { appId: string; onChanged: () => void }) {
  const [d, setD] = useState<any>(null);
  const [to, setTo] = useState<null | "PASS" | "HOLD" | "REJECT">(null);
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const load = () => api.get<any>(`/applications/${appId}`).then(setD);
  useEffect(() => { load(); setTo(null); setErr(null); }, [appId]); // eslint-disable-line
  if (!d) return <div className="card">Loading…</div>;
  const a = d.application, e = d.evaluation;
  const against = (s: string) => (s === "PASS" && ["C", "D"].includes(e?.band)) || (s === "REJECT" && ["A", "B"].includes(e?.band));
  async function save(s: string) {
    setErr(null);
    try {
      await api.post(`/applications/${appId}/status`, { status: s, reason: reason || null, reason_code: code || null });
      setTo(null); setReason(""); setCode(""); load(); onChanged();
    } catch (x) { setErr((x as ApiError).message); }
  }
  const pick = (s: "PASS" | "HOLD" | "REJECT") => (s === "REJECT" || against(s) ? setTo(s) : save(s));
  return (
    <div className="ai-card">
      <header className="row between"><b style={{ color: "var(--prg-ai-accent)" }}>AI evidence</b>{e && <Band band={e.band} score={e.score} />}</header>
      <div className="body">
        <div className="row between"><b style={{ fontSize: 14 }}>{a.full_name}</b>
          <button className="link small" onClick={() => fetch(`/api/v2/documents/${a.doc_id}`, { headers: { "X-Actor-Id": getActor() } })
            .then((r) => r.blob()).then((b) => window.open(URL.createObjectURL(b)))}>Open original PDF</button></div>
        {e ? (<>
          <div className="row" style={{ margin: "6px 0" }}><Ingest r={e} /><span className="badge ai">{e.pii_redacted_count} personal details removed before scoring</span></div>
          {e.ocr_pages > 0 && <div className="missing" style={{ marginTop: 0 }}>Read by OCR from a scan. Check the original before deciding.</div>}
          {e.partial_extraction && <div className="missing" style={{ marginTop: 0 }}>Some pages have no readable text. Check the original before deciding.</div>}
          {e.fallback && <div className="missing" style={{ marginTop: 0 }}>Scored by keyword rules, not AI.</div>}
          {e.injection_flag && <div className="missing" style={{ marginTop: 0 }}>Hidden instruction text was removed and had no effect on the score.</div>}
          {e.error && <div className="err">This file could not be read. Review it by hand.</div>}
          {e.citations.map((c: any) => (
            <div key={c.skill} className="claim"><b>{c.skill}</b><span className="span mono">p.{c.page} · char {c.offset}</span>
              <div className="small muted">“…{c.snippet}…”</div></div>))}
          {e.missing.length > 0 && <div className="missing"><b>Not found in the CV:</b> {e.missing.join(", ")}</div>}
        </>) : <div className="muted">Not screened yet.</div>}
        <div className="row" style={{ marginTop: 12 }}>
          <button className="primary" onClick={() => pick("PASS")}>Pass</button><button onClick={() => pick("HOLD")}>Hold</button><button onClick={() => pick("REJECT")}>Reject</button>
          <span className="small muted">The AI never rejects anyone.</span></div>
        {to && (<div style={{ marginTop: 8 }}>
          {to === "REJECT" && (<><label>Reason code</label><select value={code} onChange={(v) => setCode(v.target.value)}><option value="">Choose one</option>
            {REJECT_CODES.map((c) => <option key={c} value={c}>{c.replace("_", " ").toLowerCase()}</option>)}</select></>)}
          <label>{against(to) ? `This goes against Band ${e?.band}. Why? (${reason.trim().length}/20 characters)` : "Note (optional)"}</label>
          <textarea value={reason} onChange={(v) => setReason(v.target.value)} />
          <div className="row" style={{ marginTop: 8 }}><button className="primary" disabled={(against(to) && reason.trim().length < 20) || (to === "REJECT" && !code)} onClick={() => save(to)}>Save decision</button>
            <button onClick={() => setTo(null)}>Cancel</button></div></div>)}
        {err && <div className="err">{err}</div>}
        {d.history.length > 0 && <div style={{ marginTop: 10 }}>{d.history.map((h: any) => <div key={h.seq} className="small muted"><Time v={h.created_at} /> · {h.action.replace("STATUS_", "").toLowerCase()} by {h.actor_id}
          {h.payload.override ? `, against Band ${h.payload.ai_band}: “${h.payload.reason}”` : ""}</div>)}</div>}
      </div>
    </div>
  );
}

function PoolSearch({ session }: { session: Session }) {
  const [q, setQ] = useState(session.tenant_mode === "standalone" ? "Go gRPC payments architect Kafka" : "Treasury ALM Basel III salary");
  const [res, setRes] = useState<any>(null);
  useEffect(() => setRes(null), [session.actor_id]);
  return (
    <div className="card">
      <h3>Talent pool search</h3>
      <div className="row" style={{ marginTop: 8 }}><input aria-label="Search the pool" style={{ flex: 1, minWidth: 0 }} value={q} onChange={(e) => setQ(e.target.value)} />
        <button onClick={() => api.post("/pool/search", { query: q }).then(setRes)}>Search</button></div>
      {res && (<><div className="small muted" style={{ marginTop: 6 }}>{res.chunks.length} results this role may see. Filtered by the database, not by this page.</div>
        {res.chunks.map((c: any) => (
          <div key={c.chunk_id} className="claim small">{c.confidentiality_tier === "exec_band_L9" && <span className="badge lock">Exec only</span>} {c.chunk_text}</div>))}</>)}
    </div>);
}
