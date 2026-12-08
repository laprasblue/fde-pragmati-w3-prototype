import { useEffect, useState } from "react";
import { api, ApiError, Session } from "./api";

type Task = { task_id: string; node_key: string; approver_role: string; status: string; due_at: string | null;
  decided_at: string | null; decided_by: string | null; decided_via: string | null; decision_comment: string | null;
  escalated_at: string | null };
type Detail = { requisition: any; approval_tasks: Task[]; policy: any; audit: any[] };

const ROLE_LABEL: Record<string, string> = {
  branch_hiring_manager: "Branch Manager", risk_committee: "Operational Risk Committee",
};

function hoursLeft(due: string | null) {
  if (!due) return "";
  const h = (new Date(due).getTime() - Date.now()) / 3.6e6;
  return h < 0 ? `overdue ${Math.abs(h).toFixed(0)}h` : `${h.toFixed(0)}h left of 48h SLA`;
}

export default function ApprovalsTab({ reqId, session, onChange }: { reqId: string; session: Session; onChange: () => void }) {
  const [d, setD] = useState<Detail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [link, setLink] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [bundle, setBundle] = useState<any>(null);

  const load = () => api.get<Detail>(`/requisitions/${reqId}`).then(setD).catch((e) => setErr(e.message));
  useEffect(() => { setLink(null); setBundle(null); load(); }, [reqId]); // eslint-disable-line

  async function decide(t: Task, decision: "APPROVE" | "REJECT") {
    setErr(null);
    try {
      await api.post(`/approvals/${t.task_id}/decide`, { decision, comment });
      setComment(""); await load(); onChange();
    } catch (e) { setErr((e as ApiError).message); }
  }
  async function guestLink(t: Task) {
    const r = await api.post<{ url: string }>(`/approvals/${t.task_id}/guest-link`, { reviewer_label: ROLE_LABEL[t.approver_role] });
    setLink(window.location.origin + r.url);
  }
  async function tick() {
    const r = await api.post<{ escalated: number }>("/admin/sla-tick", { simulate_hours_ahead: 0 });
    setErr(r.escalated ? null : "No step is past its 48h SLA."); await load();
  }

  if (!d) return <div className="muted">Loading…</div>;
  const r = d.requisition;
  return (
    <>
      <div className="card">
        <div className="grid2">
          <div>
            <h3>Budget check (PositionBudgetPort)</h3>
            <div className="small mono">{JSON.stringify(r.budget_check)}</div>
            <div className="small muted" style={{ marginTop: 6 }}>
              {session.tenant_mode === "standalone"
                ? "StandaloneAdapter: no hcm_positions FK, no dummy HCM rows (was HTTP 422 ERR_FK_HCM_POSITION_NULL)."
                : "PeopleCoreAdapter: position read from PeopleCore; the ATS table keeps only an external reference."}
            </div>
          </div>
          <div>
            <h3>Status</h3>
            <span className={"pill " + (r.status === "OPEN" ? "ok" : r.status === "REJECTED" ? "bad" : "warn")}>{r.status}</span>
            <div className="small muted" style={{ marginTop: 6 }}>Required skills: {r.required_skills.join(", ")} · min {r.min_years} yrs</div>
          </div>
        </div>
      </div>

      {d.approval_tasks.length > 0 && (
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h3>Matrix-ApprovalGraph · {d.policy?.name}</h3>
            <button onClick={tick} title="Runs the SLA timer job now">Run 48h SLA check</button>
          </div>
          <div className="small muted">Both steps run in parallel. Quorum = all. Replaces Carbon_Matrix_Hire_Tracker_v14.xlsm + Outlook.</div>
          <div className="dag" style={{ marginTop: 10 }}>
            <div className="node"><b>Requisition submitted</b><div className="small muted">{new Date(r.created_at).toLocaleString()}</div></div>
            <div className="arrow">⇉</div>
            <div style={{ display: "grid", gap: 10 }}>
              {d.approval_tasks.map((t) => (
                <div key={t.task_id} className={"node " + t.status}>
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <b>{ROLE_LABEL[t.approver_role] || t.approver_role}</b><span className="small">{t.status}</span>
                  </div>
                  {t.status === "PENDING" && <div className="small">{hoursLeft(t.due_at)}</div>}
                  {t.escalated_at && <div className="small" style={{ color: "#dc2626" }}>Escalated (in-app + email)</div>}
                  {t.decided_at && <div className="small muted">by {t.decided_by} via {t.decided_via}</div>}
                  {t.decision_comment && <div className="small">“{t.decision_comment}”</div>}
                  {t.status === "PENDING" && (
                    <div className="row" style={{ marginTop: 6 }}>
                      {session.actor_role === t.approver_role && session.has_paid_seat && (
                        <>
                          <button className="primary" onClick={() => decide(t, "APPROVE")}>Approve</button>
                          <button className="danger" onClick={() => decide(t, "REJECT")}>Reject</button>
                        </>
                      )}
                      {t.approver_role === "risk_committee" && session.actor_role !== "risk_committee" && (
                        <button onClick={() => guestLink(t)}>Send secure link (no HR seat)</button>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
            <div className="arrow">⇉</div>
            <div className={"node " + (r.status === "OPEN" ? "APPROVED" : "")}><b>Open for screening</b>
              <div className="small muted">quorum logged + audit hash</div></div>
          </div>
          {d.approval_tasks.some((t) => t.status === "PENDING" && session.actor_role === t.approver_role) && (
            <><label>Comment (required for reject, ≥ 20 characters)</label>
              <textarea value={comment} onChange={(e) => setComment(e.target.value)} /></>
          )}
          {session.actor_role === "risk_committee" && !session.has_paid_seat && (
            <div className="note small">This user has no workbench seat. Risk Committee approves through the secure guest link.</div>
          )}
          {link && <div className="note small">72h single-step link (copy and open in a private window):<br /><a className="mono" href={link} target="_blank">{link}</a></div>}
          {err && <div className="err">{err}</div>}
        </div>
      )}

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3>Audit trail (append-only, hash-chained)</h3>
          <button onClick={() => api.get(`/requisitions/${reqId}/audit-bundle`).then(setBundle)}>Export SBV audit bundle</button>
        </div>
        <table><thead><tr><th>#</th><th>Action</th><th>Actor</th><th>Role</th><th>Hash</th><th>Time</th></tr></thead>
          <tbody>{d.audit.map((a) => (
            <tr key={a.seq}><td>{a.seq}</td><td>{a.entity_type}.{a.action}</td><td className="small">{a.actor_id}</td>
              <td className="small">{a.actor_role}</td><td className="mono">{a.hash.slice(0, 12)}…</td>
              <td className="small">{new Date(a.created_at).toLocaleString()}</td></tr>))}</tbody></table>
        {bundle && <div className="note small">Chain verification: <b>{bundle.chain_verification.valid ? "VALID" : "BROKEN"}</b>
          {" "}· {bundle.chain_verification.rows} rows · head {String(bundle.chain_verification.head_hash).slice(0, 16)}…
          · {bundle.entries.length} entries for this requisition</div>}
      </div>
    </>
  );
}

export function CreateRequisition({ session, onDone }: { session: Session; onDone: (id: string) => void }) {
  const hcm = session.tenant_mode === "hcm_coupled";
  const [positions, setPositions] = useState<any[]>([]);
  const [f, setF] = useState({ requisition_code: "", job_title: "", jd_text: "", skills: "", min_years: 3,
    position_ref: "", client_pod_id: session.client_pod_id || "" });
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (hcm) api.get<any[]>("/hcm/positions").then(setPositions); }, [hcm]);

  async function submit() {
    setErr(null);
    try {
      const r = await api.post<{ requisition_id: string }>("/requisitions", {
        requisition_code: f.requisition_code, job_title: f.job_title, jd_text: f.jd_text || f.job_title,
        required_skills: f.skills.split(",").map((s) => s.trim()).filter(Boolean), min_years: Number(f.min_years),
        position_ref: hcm ? f.position_ref || null : null, client_pod_id: hcm ? null : f.client_pod_id || null });
      onDone(r.requisition_id);
    } catch (e) { setErr(`${(e as ApiError).code}: ${(e as ApiError).message}`); }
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
        </select></>) : (<><label>Client pod</label><input value={f.client_pod_id} onChange={(e) => setF({ ...f, client_pod_id: e.target.value })} /></>)}
      <div className="row" style={{ marginTop: 12 }}><button className="primary" onClick={submit}>Create requisition</button></div>
      {err && <div className="err">{err}</div>}
    </div>
  );
}
