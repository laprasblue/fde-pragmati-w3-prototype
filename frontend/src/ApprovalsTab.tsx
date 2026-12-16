import { useEffect, useState } from "react";
import { api, ApiError, Session } from "./api";
import { Time, vnd } from "./fmt";

type Task = { task_id: string; node_key: string; approver_role: string; status: string; due_at: string | null;
  decided_at: string | null; decided_by: string | null; decided_via: string | null; decision_comment: string | null;
  escalated_at: string | null };
type Detail = { requisition: any; approval_tasks: Task[]; policy: any; audit: any[] };

const ROLE_LABEL: Record<string, string> = {
  branch_hiring_manager: "Branch Manager", risk_committee: "Operational Risk Committee" };
const hoursLeft = (due: string | null) => (due ? (new Date(due).getTime() - Date.now()) / 3.6e6 : 48);

export default function ApprovalsTab({ reqId, session, onChange }: { reqId: string; session: Session; onChange: () => void }) {
  const [d, setD] = useState<Detail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [link, setLink] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [salary, setSalary] = useState<string | null>(null);
  const [bundle, setBundle] = useState<any>(null);
  const load = () => api.get<Detail>(`/requisitions/${reqId}`).then(setD).catch((e) => setErr(e.message));
  useEffect(() => { setLink(null); setBundle(null); load(); }, [reqId]); // eslint-disable-line

  async function act(f: () => Promise<any>) {
    setErr(null);
    try { await f(); await load(); onChange(); } catch (e) { setErr((e as ApiError).message); }
  }
  const decide = (t: Task, decision: "APPROVE" | "REJECT") => act(async () => {
    await api.post(`/approvals/${t.task_id}/decide`, { decision, comment }); setComment(""); });
  const saveSalary = () => act(async () => {
    await api.patch(`/requisitions/${reqId}`, { offer_salary_vnd: Number((salary || "").replace(/\D/g, "")) }); setSalary(null); });
  async function guestLink(t: Task) {
    const r = await api.post<{ url: string }>(`/approvals/${t.task_id}/guest-link`, { reviewer_label: ROLE_LABEL[t.approver_role] });
    setLink(window.location.origin + r.url);
  }
  async function tick() {
    const r = await api.post<{ escalated: number }>("/admin/sla-tick", { simulate_hours_ahead: 0 });
    setErr(r.escalated ? null : "Nothing is past its 48h deadline."); await load();
  }

  if (!d) return <div className="muted">{err || "Loading…"}</div>;
  const r = d.requisition, hcm = session.tenant_mode === "hcm_coupled";
  const canEdit = hcm && ["recops", "branch_hiring_manager", "hr_director"].includes(session.actor_role);
  return (
    <>
      <div className="card">
        <h3>Terms</h3>
        <dl className="kv">
          <dt>Must have</dt><dd>{r.required_skills.join(", ")}, {Number(r.min_years)}+ years</dd>
          {hcm ? (<><dt>Position</dt><dd className="mono">{r.hcm_position_ref}, budgeted in PeopleCore</dd>
            <dt>Offer salary</dt><dd>{salary == null ? (<><b className="num">{vnd(r.offer_salary_vnd)}</b> per month {canEdit &&
              <button className="link small" onClick={() => setSalary(String(r.offer_salary_vnd || ""))}>Change</button>}</>) : (
              <span className="row"><input aria-label="Offer salary in VND" value={salary} onChange={(e) => setSalary(e.target.value)} autoFocus />
                <button className="sm primary" onClick={saveSalary}>Save</button><button className="sm" onClick={() => setSalary(null)}>Cancel</button>
                {d.approval_tasks.some((t) => t.status === "APPROVED") && <span className="small muted">Changing an approved salary freezes the requisition.</span>}</span>)}</dd></>)
            : (<><dt>Client pod</dt><dd className="mono">{r.client_pod_id}</dd><dt>HCM position</dt><dd>Not needed. Budget stays in the Bench ERP.</dd></>)}
          {r.frozen_reason && (<><dt>Why frozen</dt><dd>{r.frozen_reason.replace("offer_salary_vnd", "offer salary").replace(/\d{7,}/g, (n: string) => vnd(n))}</dd></>)}
        </dl>
        {err && <div className="err" role="alert">{err}</div>}
      </div>

      {d.approval_tasks.length > 0 && (
        <div className="card">
          <div className="row between"><h3>Approval</h3><button className="sm" onClick={tick}>Run 48h deadline check</button></div>
          <div className="dag">
            <div className="node"><b>Submitted</b><div className="small muted"><Time v={r.created_at} /></div></div>
            <div className="arrow">→</div>
            <div className="quorum"><span className="small muted">Both must approve, in any order, within 48h</span>
              {d.approval_tasks.map((t) => { const h = hoursLeft(t.due_at); return (
                <div key={t.task_id} className={"node " + t.status + (t.status === "PENDING" && h < 0 ? " late" : "")}>
                  <div className="row between"><b>{ROLE_LABEL[t.approver_role] || t.approver_role}</b>
                    {t.status === "APPROVED" ? <span className="badge ok">Approved</span> : t.status === "REJECTED" ? <span className="badge bad">Rejected</span>
                      : t.escalated_at ? <span className="badge warn">Escalated, reminder sent</span>
                      : <span className={"badge " + (h < 0 ? "warn" : "info")}>{h < 0 ? `${Math.ceil(-h)}h overdue` : `${Math.floor(h)}h left`}</span>}</div>
                  {t.decided_at && <div className="small muted"><Time v={t.decided_at} /> · {t.decided_via === "guest_link" ? "by secure link, no HR seat" : "in the app"}</div>}
                  {t.decision_comment && <div className="small">“{t.decision_comment}”</div>}
                  {t.status === "PENDING" && (<div className="row" style={{ marginTop: 8 }}>
                    {session.actor_role === t.approver_role && session.has_paid_seat && (<>
                      <button className="sm primary" onClick={() => decide(t, "APPROVE")}>Approve</button><button className="sm" onClick={() => decide(t, "REJECT")}>Reject</button>
                      <input aria-label="Comment" style={{ flex: 1, height: 28 }} placeholder="Comment, 20+ characters to reject" value={comment} onChange={(e) => setComment(e.target.value)} /></>)}
                    {t.approver_role === "risk_committee" && session.actor_role !== "risk_committee" && (
                      <button className="sm" onClick={() => guestLink(t)}>Create secure link</button>)}</div>)}
                </div>); })}
            </div>
            <div className="arrow">→</div>
            <div className={"node " + (r.status === "OPEN" ? "APPROVED" : "")}><b>Screening</b><div className="small muted">{r.status === "OPEN" ? "Open" : "Waiting for both"}</div></div>
          </div>
          {session.actor_role === "risk_committee" && !session.has_paid_seat && <div className="note">You have no workbench seat. Approve through the secure link you were sent.</div>}
          {link && <div className="note">Link for this approval only, valid 72h: <a className="mono" href={link} target="_blank" rel="noreferrer">{link}</a></div>}
        </div>)}

      <div className="card flush">
        <div className="head row between"><h3>Audit trail</h3>
          <button className="sm" onClick={() => api.get(`/requisitions/${reqId}/audit-bundle`).then(setBundle)}>Verify and export</button></div>
        {bundle && <div className={bundle.chain_verification.valid ? "note" : "err"} style={{ margin: 12 }}>
          {bundle.chain_verification.valid ? `Chain intact: ${bundle.chain_verification.rows} linked entries, ${bundle.entries.length} for this requisition.` : "Chain broken: an entry was altered."}</div>}
        <table><thead><tr><th>Time</th><th>Event</th><th>Actor</th><th>Hash</th></tr></thead>
          <tbody>{[...d.audit].reverse().map((a) => (
            <tr key={a.seq}><td className="nowrap"><Time v={a.created_at} /></td><td>{`${a.entity_type} ${a.action}`.replace(/_/g, " ").toLowerCase()}</td>
              <td>{a.actor_id}</td><td className="mono">{a.hash.slice(0, 12)}…</td></tr>))}</tbody></table>
      </div>
    </>
  );
}

export function CreateRequisition({ session, onDone }: { session: Session; onDone: (id: string) => void }) {
  const hcm = session.tenant_mode === "hcm_coupled";
  const [positions, setPositions] = useState<any[]>([]);
  const [f, setF] = useState({ requisition_code: "", job_title: "", jd_text: "", skills: "", min_years: 3,
    position_ref: "", offer_salary_vnd: "", client_pod_id: session.client_pod_id || "" });
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (hcm) api.get<any[]>("/hcm/positions").then(setPositions); }, [hcm]);

  async function submit() {
    setErr(null);
    try {
      const r = await api.post<{ requisition_id: string }>("/requisitions", {
        requisition_code: f.requisition_code, job_title: f.job_title, jd_text: f.jd_text || f.job_title,
        required_skills: f.skills.split(",").map((s) => s.trim()).filter(Boolean), min_years: Number(f.min_years),
        position_ref: hcm ? f.position_ref || null : null, offer_salary_vnd: hcm && f.offer_salary_vnd ? Number(f.offer_salary_vnd.replace(/\D/g, "")) : null, client_pod_id: hcm ? null : f.client_pod_id || null });
      onDone(r.requisition_id);
    } catch (e) { setErr((e as ApiError).message); }
  }
  return (
    <div className="card" style={{ maxWidth: 640 }}>
      <h2>New requisition</h2>
      <div className="small muted">{hcm ? "Carbon Bank: pick a budgeted PeopleCore position. Approval goes to Branch Manager + Risk Committee in parallel."
        : "Silico standalone: no HCM fields. The pod comes from your workspace."}</div>
      <label>Requisition code</label><input value={f.requisition_code} onChange={(e) => setF({ ...f, requisition_code: e.target.value })} placeholder={hcm ? "REQ-CB-2026-120" : "REQ-SIL-2026-330"} />
      <label>Job title</label><input style={{ width: "100%" }} value={f.job_title} onChange={(e) => setF({ ...f, job_title: e.target.value })} />
      <label>Required skills (comma separated)</label><input style={{ width: "100%" }} value={f.skills} onChange={(e) => setF({ ...f, skills: e.target.value })} placeholder={hcm ? "Operational risk, Basel III, RCSA" : "Go, Kubernetes, PostgreSQL"} />
      <label>Minimum years</label><input type="number" value={f.min_years} onChange={(e) => setF({ ...f, min_years: Number(e.target.value) })} />
      {hcm ? (<><label>PeopleCore position (budget)</label>
        <select value={f.position_ref} onChange={(e) => setF({ ...f, position_ref: e.target.value })}>
          <option value="">— choose —</option>
          {positions.map((p) => <option key={p.position_id} value={p.position_id}>{p.position_id} · {p.title} · {p.org_name}{p.is_open ? "" : " (no budget)"}</option>)}
        </select><label>Offer salary (VND per month)</label><input value={f.offer_salary_vnd} onChange={(e) => setF({ ...f, offer_salary_vnd: e.target.value })} placeholder="28.000.000" /></>) : (<><label>Client pod</label><input value={f.client_pod_id} onChange={(e) => setF({ ...f, client_pod_id: e.target.value })} /></>)}
      <div className="row" style={{ marginTop: 12 }}><button className="primary" onClick={submit}>Create requisition</button></div>
      {err && <div className="err">{err}</div>}
    </div>
  );
}
