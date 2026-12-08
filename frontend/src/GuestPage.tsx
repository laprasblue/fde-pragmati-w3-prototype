import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { BlindCard } from "./BlindShareTab";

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
      setDone(r.requisition_status ? `Recorded. Requisition is now ${r.requisition_status}.` : "Recorded. Thank you.");
      load();
    } catch (e) { setErr({ code: (e as ApiError).code, message: (e as ApiError).message, status: (e as ApiError).status }); }
  }

  if (err) return <div className="guest"><div className="card"><h2>Link unavailable</h2>
    <div className="err">{err.message}</div><div className="small muted">HTTP {err.status} · {err.code}</div></div></div>;
  if (!d) return <div className="guest muted">Loading…</div>;

  return (
    <div className="guest">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
        <div><b>Pragmati secure review</b> <span className="pill">{d.reviewer_label}</span></div>
        <span className="pill warn">Expires {new Date(d.expires_at).toLocaleString()}</span>
      </div>
      <div className="note small">{d.notice} No Pragmati account or HR seat needed.</div>
      {done && <div className="note">{done}</div>}

      {d.purpose === "approval" && d.task && (
        <div className="card">
          <h2>Approval request · {d.task.requisition_code}</h2>
          <div><b>{d.task.job_title}</b></div>
          <div className="small muted">{d.task.jd_text}</div>
          <div className="small mono" style={{ marginTop: 6 }}>Budget: {JSON.stringify(d.task.budget_check)}</div>
          <div style={{ marginTop: 8 }}>Your step: <b>{d.task.node_key}</b> · status <b>{d.task.status}</b></div>
          {d.task.status === "PENDING" && (<>
            <label>Comment (required to reject, ≥ 20 characters)</label>
            <textarea value={comment.task || ""} onChange={(e) => setComment({ ...comment, task: e.target.value })} />
            <div className="row" style={{ marginTop: 8 }}>
              <button className="primary" onClick={() => decide("APPROVE")}>Approve</button>
              <button className="danger" onClick={() => decide("REJECT")}>Reject</button>
            </div></>)}
        </div>)}

      {d.purpose === "client_review" && (<>
        <h2>{d.requisition?.job_title} · {d.profiles.length} anonymised candidates</h2>
        {d.profiles.map((p: any) => {
          const r = d.reviews.find((x: any) => x.profile_id === p.profile_id);
          return (
            <div key={p.profile_id} className="card">
              <BlindCard c={p.content} />
              {r ? <div className="note small">Your feedback: <b>{r.decision}</b>{r.comment ? ` — “${r.comment}”` : ""}</div> : (<>
                <label>Feedback for the recruiter</label>
                <textarea value={comment[p.profile_id] || ""} onChange={(e) => setComment({ ...comment, [p.profile_id]: e.target.value })} />
                <div className="row" style={{ marginTop: 6 }}>
                  <button className="primary" onClick={() => decide("INTERESTED", p.profile_id)}>Interested — book interview</button>
                  <button onClick={() => decide("NOT_NOW", p.profile_id)}>Not now</button>
                </div></>)}
            </div>);
        })}
      </>)}
    </div>
  );
}
