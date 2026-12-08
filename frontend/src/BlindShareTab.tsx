import { useEffect, useState } from "react";
import { api, ApiError, Session } from "./api";
import type { Req } from "./App";

export function BlindCard({ c }: { c: any }) {
  return (
    <div className="blind">
      <div className="hdr"><b>{c.alias}</b><span className="small muted">{c.template}</span></div>
      <div><b>{c.headline}</b></div>
      <div className="small muted">AI band {c.ai_band} · CV pages parsed {c.pages_parsed}</div>
      <div style={{ marginTop: 8 }}><div className="small muted">Summary</div><div>{c.summary}</div></div>
      <div style={{ marginTop: 8 }}><div className="small muted">Verified skills (CV page)</div>
        <div className="row small">{c.skills.map((s: any) => <span key={s.skill} className="pill ok">{s.skill} · p{s.evidence_page}</span>)}</div></div>
      {c.experience.length > 0 && (
        <div style={{ marginTop: 8 }}><div className="small muted">Experience</div>
          {c.experience.map((x: any, i: number) => <div key={i} className="small">{x.period} · {x.role} · <i>{x.employer}</i></div>)}</div>)}
    </div>
  );
}

export default function BlindShareTab({ req, session }: { req: Req; session: Session }) {
  const [apps, setApps] = useState<any[]>([]);
  const [profiles, setProfiles] = useState<any[]>([]);
  const [links, setLinks] = useState<any[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [label, setLabel] = useState("EU Insurtech engineering lead");
  const [newLink, setNewLink] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [edit, setEdit] = useState<{ id: string; text: string } | null>(null);
  const [lastGen, setLastGen] = useState<string | null>(null);

  const load = () => {
    api.get<any[]>(`/requisitions/${req.requisition_id}/applications?limit=50`).then((r) => setApps(r.filter((x) => ["PASS", "HOLD"].includes(x.status))));
    api.get<any[]>(`/requisitions/${req.requisition_id}/blind-profiles`).then(setProfiles);
    api.get<any[]>(`/requisitions/${req.requisition_id}/guest-links`).then(setLinks);
  };
  useEffect(() => { setNewLink(null); setPicked([]); load(); }, [req.requisition_id]); // eslint-disable-line

  async function gen(appId: string) {
    setErr(null); setBusy(appId);
    try {
      const r = await api.post<any>(`/applications/${appId}/blind-profile`);
      setLastGen(`${r.alias} generated in ${r.duration_sec}s · ${r.content.masking_report.total} items masked · ${r.status}`);
      load();
    } catch (e) { setErr((e as ApiError).message); } finally { setBusy(null); }
  }
  async function saveEdit() {
    if (!edit) return;
    await api.patch(`/blind-profiles/${edit.id}`, { summary: edit.text }); setEdit(null); load();
  }
  async function share() {
    setErr(null);
    try {
      const r = await api.post<any>(`/requisitions/${req.requisition_id}/client-review-links`, { profile_ids: picked, reviewer_label: label });
      setNewLink(window.location.origin + r.url); setPicked([]); load();
    } catch (e) { setErr(`${(e as ApiError).code}: ${(e as ApiError).message}`); }
  }
  const done = new Set(profiles.map((p) => p.application_id));

  return (
    <>
      <div className="card">
        <h3>1 · Candidates to package (status PASS / HOLD)</h3>
        <div className="small muted">Replaces copy-paste into Word (20–40 min per CV) and the banned public ChatGPT. Uses the full parsed CV, strict PII scan, employer names replaced.</div>
        <table style={{ marginTop: 6 }}><thead><tr><th>Candidate (internal)</th><th>Band</th><th>Status</th><th></th></tr></thead>
          <tbody>{apps.map((a) => (
            <tr key={a.application_id}><td>{a.full_name}</td><td><span className={"band " + a.band}>{a.band}</span></td>
              <td><span className={"status " + a.status}>{a.status}</span></td>
              <td>{done.has(a.application_id) ? <span className="small muted">profile created</span> :
                <button disabled={busy === a.application_id} onClick={() => gen(a.application_id)}>Generate blind CV</button>}</td></tr>))}
            {!apps.length && <tr><td colSpan={4} className="muted small">No PASS/HOLD candidates yet. Set statuses in the CV screening tab.</td></tr>}
          </tbody></table>
        {lastGen && <div className="note small">{lastGen}</div>}
      </div>

      <div className="card">
        <h3>2 · Blind profiles</h3>
        <div className="grid2">
          {profiles.map((p) => (
            <div key={p.profile_id}>
              <div className="row small" style={{ marginBottom: 4 }}>
                <input type="checkbox" disabled={p.status !== "READY"} checked={picked.includes(p.profile_id)}
                       onChange={() => setPicked(picked.includes(p.profile_id) ? picked.filter((x) => x !== p.profile_id) : [...picked, p.profile_id])} />
                <span className={"pill " + (p.status === "READY" ? "ok" : "bad")}>{p.status}</span>
                <span className="muted">masked: {Object.entries(p.content.masking_report.by_kind).map(([k, v]) => `${k} ${v}`).join(", ")}</span>
                <a href="#" onClick={(e) => { e.preventDefault(); setEdit({ id: p.profile_id, text: p.content.summary }); }}>edit summary</a>
              </div>
              {p.residual_findings.length > 0 && <div className="err small">Residual PII found, sharing blocked: {p.residual_findings.map((f: any) => `${f.kind} (${f.preview})`).join(", ")}</div>}
              <BlindCard c={p.content} />
            </div>))}
        </div>
        {!profiles.length && <div className="muted small">No blind profiles yet.</div>}
        {edit && (<div style={{ marginTop: 8 }}><label>Edit summary (re-scanned for PII on save)</label>
          <textarea value={edit.text} onChange={(e) => setEdit({ ...edit, text: e.target.value })} />
          <div className="row"><button className="primary" onClick={saveEdit}>Save & re-scan</button><button onClick={() => setEdit(null)}>Cancel</button></div></div>)}
      </div>

      <div className="card">
        <h3>3 · Guest-ReviewTokenModal (72h, read-only, no Pragmati seat)</h3>
        <div className="row"><label style={{ margin: 0 }}>Reviewer</label><input value={label} onChange={(e) => setLabel(e.target.value)} />
          <button className="primary" disabled={!picked.length} onClick={share}>Create client review link ({picked.length})</button></div>
        <div className="small muted" style={{ marginTop: 4 }}>Scope: this requisition{req.client_pod_id ? ` · pod ${req.client_pod_id}` : ""} · only the selected profiles · revocable · every view is audited.</div>
        {newLink && <div className="note small">Send this link to the client (open it in a private window to test):<br /><a className="mono" href={newLink} target="_blank">{newLink}</a></div>}
        {err && <div className="err">{err}</div>}
        <table style={{ marginTop: 8 }}><thead><tr><th>Link</th><th>Purpose</th><th>Reviewer</th><th>Views</th><th>Expires</th><th>Feedback captured</th><th></th></tr></thead>
          <tbody>{links.map((l) => (
            <tr key={l.link_id}><td className="mono">{l.link_id}</td><td className="small">{l.purpose}</td><td className="small">{l.reviewer_label}</td><td>{l.view_count}</td>
              <td className="small">{l.revoked_at ? <span className="pill bad">revoked</span> : new Date(l.expires_at).toLocaleString()}</td>
              <td className="small">{l.reviews.map((r: any, i: number) => <div key={i}>{r.decision}{r.comment ? ` — “${r.comment}”` : ""}</div>)}</td>
              <td>{!l.revoked_at && <button className="danger" onClick={() => api.post(`/guest-links/${l.link_id}/revoke`).then(load)}>Revoke</button>}</td></tr>))}</tbody></table>
        {session.tenant_mode === "hcm_coupled" && <div className="small muted" style={{ marginTop: 6 }}>Carbon Bank uses the same link primitive for Risk Committee approvals (see Approval tab).</div>}
      </div>
    </>
  );
}
