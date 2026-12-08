import { useCallback, useEffect, useState } from "react";
import { api, ApiError, getActor, Session, setActor } from "./api";
import ApprovalsTab, { CreateRequisition } from "./ApprovalsTab";
import ScreeningTab from "./ScreeningTab";
import BlindShareTab from "./BlindShareTab";
import TelemetryConsole from "./TelemetryConsole";

type Actor = { user_id: string; tenant_id: string; tenant_mode: string; display_name: string; role: string;
  client_pod_id: string | null; has_paid_seat: boolean };
export type Req = { requisition_id: string; requisition_code: string; job_title: string; status: string;
  client_pod_id: string | null; confidentiality_tier: string; applications: number; pending_approvals: number };

export default function App() {
  const [actors, setActors] = useState<Actor[]>([]);
  const [session, setSession] = useState<Session | null>(null);
  const [reqs, setReqs] = useState<Req[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [tab, setTab] = useState<"approval" | "screening" | "share">("screening");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => { api.get<Actor[]>("/actors").then(setActors); }, []);
  useEffect(() => {
    setError(null);
    api.get<Session>("/session").then(setSession).catch((e: ApiError) => setError(e.message));
    api.get<Req[]>("/requisitions").then((r) => {
      setReqs(r);
      if (!sel || !r.find((x) => x.requisition_id === sel)) setSel(r[0]?.requisition_id ?? null);
    });
  }, [tick]); // eslint-disable-line react-hooks/exhaustive-deps

  const current = reqs.find((r) => r.requisition_id === sel);
  const isStandalone = session?.tenant_mode === "standalone";

  function switchActor(a: string) {
    setActor(a); setSel(null); setCreating(false); refresh();
    api.ui("ui.view_opened", "Topbar.switchActor", { view: "workbench" });
  }

  return (
    <>
      <div className="topbar">
        <div className="brand">Pragmati TalentFlow<small>W3 prototype · F4 + CB-F1 + SI-F5</small></div>
        {session && (
          <>
            <span className={"pill " + (isStandalone ? "sa" : "hcm")}>
              {isStandalone ? "Standalone ATS" : "HCM-integrated (PeopleCore)"}
            </span>
            <span className="pill">{session.tenant_name}</span>
            {session.client_pod_id && <span className="pill">pod: {session.client_pod_id}</span>}
            {session.circuit_open && <span className="pill bad">DETERMINISTIC_FALLBACK_ACTIVE</span>}
          </>
        )}
        <div className="spacer" />
        <label style={{ margin: 0 }}>Signed in as (mock SSO)</label>
        <select value={getActor()} onChange={(e) => switchActor(e.target.value)}>
          {actors.map((a) => (
            <option key={a.user_id} value={a.user_id}>
              {a.tenant_id === "ten_carbon_bank" ? "Carbon Bank" : "Silico"} · {a.display_name}
            </option>
          ))}
        </select>
      </div>
      {error && <div className="err">{error}</div>}
      <div className="layout">
        <aside className="side">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
            <b>Requisitions</b>
            <button onClick={() => { setCreating(true); setSel(null); }}>+ New</button>
          </div>
          {reqs.map((r) => (
            <div key={r.requisition_id} className={"req " + (r.requisition_id === sel ? "on" : "")}
                 onClick={() => { setSel(r.requisition_id); setCreating(false); }}>
              <div className="code">{r.requisition_code}{r.client_pod_id ? ` · ${r.client_pod_id}` : ""}</div>
              <div>{r.job_title}</div>
              <div className="row small" style={{ marginTop: 3 }}>
                <span className={"pill " + (r.status === "OPEN" ? "ok" : r.status === "REJECTED" ? "bad" : "warn")}>
                  {r.status}</span>
                {r.confidentiality_tier === "exec_band_L9" && <span className="pill bad">exec_band_L9</span>}
                <span className="muted">{r.applications} CVs</span>
              </div>
            </div>
          ))}
          {!reqs.length && <div className="muted small">No requisitions visible for this role.</div>}
          {session && !session.exec_comp_authorized && session.tenant_mode === "hcm_coupled" && (
            <div className="note small">Confidential exec_band_L9 requisitions are hidden for this role (RLS).</div>
          )}
        </aside>
        <main className="main">
          {creating && session && (
            <CreateRequisition session={session} onDone={(id) => { setCreating(false); setSel(id); setTab("approval"); refresh(); }} />
          )}
          {!creating && current && session && (
            <>
              <div className="row">
                <h2 style={{ margin: 0 }}>{current.job_title}</h2>
                <span className="pill">{current.requisition_code}</span>
              </div>
              <div className="tabs">
                <button className={tab === "approval" ? "on" : ""} onClick={() => setTab("approval")}>
                  {isStandalone ? "Requisition" : "Approval (CB-F1)"}</button>
                <button className={tab === "screening" ? "on" : ""} onClick={() => setTab("screening")}>
                  CV screening (F4)</button>
                <button className={tab === "share" ? "on" : ""} onClick={() => setTab("share")}>
                  {isStandalone ? "Blind CV & client review (SI-F5)" : "Shared reviews"}</button>
              </div>
              {tab === "approval" && <ApprovalsTab reqId={current.requisition_id} session={session} onChange={refresh} />}
              {tab === "screening" && <ScreeningTab req={current} session={session} onChange={refresh} />}
              {tab === "share" && <BlindShareTab req={current} session={session} />}
            </>
          )}
        </main>
      </div>
      {session && <TelemetryConsole key={session.actor_id} />}
    </>
  );
}
