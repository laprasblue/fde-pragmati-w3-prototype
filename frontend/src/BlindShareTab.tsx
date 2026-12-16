import { useEffect, useState } from "react";
import { api, ApiError, Session } from "./api";
import type { Req } from "./App";
import { Band, Time } from "./fmt";

export function BlindCard({ c }: { c: any }) {
  return (
    <div className="blind">
      <div className="hdr"><h3>{c.alias}</h3><span className="num muted">{c.headline.split(" · ")[0].replace("yrs", "years")}</span></div>
      <div>{c.summary}</div>
      <h4>Skills found in the CV</h4>
      <div className="row">{c.skills.map((s: any) => <span key={s.skill} className="badge">{s.skill}<span className="mono muted">p.{s.evidence_page}</span></span>)}</div>
      {c.experience.length > 0 && (<><h4>Experience</h4>
        {c.experience.map((x: any, i: number) => <div key={i} className="num">{x.period} · {x.role}, {x.employer}</div>)}</>)}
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
      setLastGen(`${r.alias} ready in ${r.duration_sec}s. ${r.content.masking_report.total} personal details removed.`);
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
    } catch (e) { setErr((e as ApiError).message); }
  }
  const done = new Set(profiles.map((p) => p.application_id));

  return (
    <>
      <div className="card">
        <h3>1. Make blind CVs</h3>
        <div className="small muted">Name, contacts, links and employers are removed on the server, then the result is scanned again.</div>
        <div className="scroll" style={{ marginTop: 6 }}><table><thead><tr><th>Candidate (internal only)</th><th>Band</th><th>Status</th><th></th></tr></thead>
          <tbody>{apps.map((a) => (
            <tr key={a.application_id}><td>{a.full_name}</td><td><Band band={a.band} score={a.score} short /></td>
              <td>{a.status === "PASS" ? "Pass" : "Hold"}</td>
              <td>{done.has(a.application_id) ? <span className="muted">Done</span> :
                <button className="sm" disabled={busy === a.application_id} onClick={() => gen(a.application_id)}>Make blind CV</button>}</td></tr>))}
            {!apps.length && <tr><td colSpan={4} className="muted small">Mark candidates as Pass or Hold in CV screening first.</td></tr>}
          </tbody></table></div>
        {lastGen && <div className="note small">{lastGen}</div>}
      </div>

      <div className="card">
        <h3>2. Check them</h3>
        <div className="grid2">
          {profiles.map((p) => (
            <div key={p.profile_id}>
              <div className="row small" style={{ marginBottom: 4 }}>
                <input type="checkbox" disabled={p.status !== "READY"} checked={picked.includes(p.profile_id)}
                       onChange={() => setPicked(picked.includes(p.profile_id) ? picked.filter((x) => x !== p.profile_id) : [...picked, p.profile_id])} />
                <span className={"badge " + (p.status === "READY" ? "ok" : "bad")}>{p.status === "READY" ? "Safe to share" : "Blocked"}</span>
                <span className="muted" title={Object.entries(p.content.masking_report.by_kind).map(([k, v]) => `${k} ${v}`).join(", ")}>{p.content.masking_report.total} details removed</span>
                <button className="link small" onClick={() => setEdit({ id: p.profile_id, text: p.content.summary })}>Edit summary</button>
              </div>
              {p.residual_findings.length > 0 && <div className="err small">Personal details found, sharing is blocked: {p.residual_findings.map((f: any) => `${f.kind} (${f.preview})`).join(", ")}</div>}
              <div className="card" style={{ margin: 0 }}><BlindCard c={p.content} /></div>
            </div>))}
        </div>
        {!profiles.length && <div className="muted small">No blind profiles yet.</div>}
        {edit && (<div style={{ marginTop: 8 }}><label>Summary (scanned again when you save)</label>
          <textarea value={edit.text} onChange={(e) => setEdit({ ...edit, text: e.target.value })} />
          <div className="row"><button className="primary" onClick={saveEdit}>Save and scan</button><button onClick={() => setEdit(null)}>Cancel</button></div></div>)}
      </div>

      <div className="card">
        <h3>3. Send to the client</h3>
        <div className="row"><label style={{ margin: 0 }}>Reviewer</label><input value={label} onChange={(e) => setLabel(e.target.value)} />
          <button className="primary" disabled={!picked.length} onClick={share}>Create link ({picked.length})</button></div>
        <div className="small muted" style={{ marginTop: 4 }}>Valid 72h, shows only the profiles you ticked, can be revoked, every view is logged.</div>
        {newLink && <div className="note small">Client link: <a className="mono" href={newLink} target="_blank">{newLink}</a></div>}
        {err && <div className="err">{err}</div>}
        <table style={{ marginTop: 8 }}><thead><tr><th>Reviewer</th><th>Views</th><th>Expires</th><th>Client feedback</th><th></th></tr></thead>
          <tbody>{links.map((l) => (
            <tr key={l.link_id}><td>{l.reviewer_label}</td><td>{l.view_count}</td>
              <td className="small">{l.revoked_at ? <span className="badge bad">Revoked</span> : <Time v={l.expires_at} />}</td>
              <td className="small">{l.reviews.map((r: any, i: number) => <div key={i}>{r.decision === "INTERESTED" ? "Wants an interview" : "Not now"}{r.comment ? ` — “${r.comment}”` : ""}</div>)}</td>
              <td>{!l.revoked_at && <button className="sm" onClick={() => api.post(`/guest-links/${l.link_id}/revoke`).then(load)}>Revoke</button>}</td></tr>))}</tbody></table>
        {session.tenant_mode === "hcm_coupled" && <div className="small muted" style={{ marginTop: 6 }}>Carbon Bank uses the same link primitive for Risk Committee approvals (see Approval tab).</div>}
      </div>
    </>
  );
}
