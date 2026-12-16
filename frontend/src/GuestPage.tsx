import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { BlindCard } from "./BlindShareTab";
import { Time, vnd } from "./fmt";

// Zero-seat guest view: no login, no X-Actor-Id. Works for Carbon Risk Committee and Silico clients.
export default function GuestPage({ token }: { token: string }) {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<{ code: string; message: string; status: number } | null>(null);
  const [comment, setComment] = useState<Record<string, string>>({});
  const [done, setDone] = useState<string | null>(null);

  const load = () => api.guestGet<any>(`/guest/${token}`).then(setD)
    .catch((e: ApiError) => setErr({ code: e.code, message: e.message, status: e.status }));
  useEffect(() => { load(); }, [token]); // eslint-disable-line

  async function decide(decision: string, profile_id?: string) {
    try {
      const r = await api.guestPost<any>(`/guest/${token}/decision`, { decision, profile_id, comment: comment[profile_id || "task"] || null });
      setDone(r.requisition_status ? (r.requisition_status === "OPEN" ? "Approved. Both approvers have signed, hiring can start." : "Recorded.") : "Thank you. The recruiter has your feedback.");
      load();
    } catch (e) { setErr({ code: (e as ApiError).code, message: (e as ApiError).message, status: (e as ApiError).status }); }
  }

  useEffect(() => { if (d) document.title = `${d.brand.name} review`; }, [d]);

  if (err) return <div className="guest"><h2>This link no longer works</h2><div className="err">{err.message}</div></div>;
  if (!d) return <div className="guest muted">Loading…</div>;
  const left = Math.max(0, Math.floor((new Date(d.expires_at).getTime() - Date.now()) / 3.6e6));
  const t = d.task;

  return (
    <>
      <div className="strip"><span>{d.notice}</span><span className="num nowrap">Expires in {left}h</span></div>
      <div className="guest">
        <div className="guest-head row between"><h2>{d.brand.name}</h2><span className="muted">For {d.reviewer_label}</span></div>
        {done && <div className="note" role="status">{done}</div>}

        {d.purpose === "approval" && t && (
          <div className="card">
            <h3>Approve hiring: {t.job_title}</h3>
            <dl className="kv"><dt>Requisition</dt><dd className="mono">{t.requisition_code}</dd>
              <dt>Requirements</dt><dd>{t.jd_text}</dd>
              <dt>Offer salary</dt><dd className="num"><b>{vnd(t.offer_salary_vnd)}</b> per month</dd>
              <dt>Budget</dt><dd>Open position in PeopleCore</dd>
              <dt>Decide by</dt><dd><Time v={t.due_at} /></dd></dl>
            {t.frozen_reason && <div className="err">Approved before, then changed: {t.frozen_reason.replace("Changed after approval: ", "").replace("offer_salary_vnd", "offer salary").replace(/\d{7,}/g, (n: string) => vnd(n))}. Please review again.</div>}
            {t.status === "PENDING" ? (<><label>Comment (20+ characters if you reject)</label>
              <textarea value={comment.task || ""} onChange={(e) => setComment({ ...comment, task: e.target.value })} /></>)
              : <div className="note">This step is {t.status.toLowerCase()}.</div>}
          </div>)}

        {d.purpose === "client_review" && (<>
          <h3 style={{ marginBottom: 12 }}>{d.requisition?.job_title}: {d.profiles.length} {d.profiles.length === 1 ? "candidate" : "candidates"}</h3>
          {d.profiles.map((p: any) => {
            const r = d.reviews.find((x: any) => x.profile_id === p.profile_id);
            return (
              <div key={p.profile_id} className="card">
                <BlindCard c={p.content} />
                {r ? <div className="note">You said: {r.decision === "INTERESTED" ? "request interview" : "not now"}{r.comment ? `. “${r.comment}”` : ""}</div> : (<>
                  <label>Feedback for the recruiter (optional)</label>
                  <textarea value={comment[p.profile_id] || ""} onChange={(e) => setComment({ ...comment, [p.profile_id]: e.target.value })} />
                  <div className="row" style={{ marginTop: 8 }}>
                    <button className="primary" onClick={() => decide("INTERESTED", p.profile_id)}>Request interview</button>
                    <button onClick={() => decide("NOT_NOW", p.profile_id)}>Not now</button></div></>)}
              </div>);
          })}</>)}
      </div>
      {d.purpose === "approval" && t?.status === "PENDING" && (
        <div className="actionbar"><span className="muted">{d.reviewer_label}, this approval only</span>
          <span className="row"><button onClick={() => decide("REJECT")}>Reject</button><button className="primary" onClick={() => decide("APPROVE")}>Approve</button></span></div>)}
    </>
  );
}
