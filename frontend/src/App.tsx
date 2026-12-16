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

export const STATUS: Record<string, [string, string]> = { OPEN: ["Open", "ok"], PENDING_APPROVAL: ["Awaiting approval", "warn"],
  FROZEN: ["Frozen", "lock"], REJECTED: ["Rejected", "bad"], DRAFT: ["Draft", ""] };
export function ReqStatus({ s }: { s: string }) {
  const [t, c] = STATUS[s] || [s, ""];
  return <span className={"badge " + c}>{t}</span>;
}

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

  useEffect(() => { document.title = "Pragmati TalentFlow"; api.get<Actor[]>("/actors").then(setActors); }, []);
  useEffect(() => {
    setError(null);
    api.get<Session>("/session").then(setSession).catch((e: ApiError) => setError(e.message));
    api.get<Req[]>("/requisitions").then((r) => {
      setReqs(r);
      setSel((s) => (s && r.find((x) => x.requisition_id === s) ? s : (r.find((x) => x.applications > 10) ?? r[0])?.requisition_id ?? null));
    });
  }, [tick]);

  const current = reqs.find((r) => r.requisition_id === sel);
  const standalone = session?.tenant_mode === "standalone";

  function switchActor(a: string) {
    setActor(a); setSel(null); setCreating(false); refresh();
    api.ui("ui.view_opened", "Topbar.switchActor", { view: "workbench" });
  }

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand"><span>P</span>TalentFlow</div>
        <div className="sec">Requisitions<button className="sm" onClick={() => { setCreating(true); setSel(null); }}>New</button></div>
        {reqs.map((r) => (
          <div key={r.requisition_id} className={"req " + (r.requisition_id === sel ? "on" : "")}
               onClick={() => { setSel(r.requisition_id); setCreating(false); }}>
            <div className="mono muted">{r.requisition_code}</div>
            <b>{r.job_title}</b>
            <div className="row small" style={{ marginTop: 4 }}><ReqStatus s={r.status} />
              {r.confidentiality_tier === "exec_band_L9" && <span className="badge lock">Exec only</span>}
              <span className="muted">{r.applications} CVs</span></div>
          </div>))}
        {!reqs.length && <div className="muted small" style={{ padding: 12 }}>No requisitions for this role.</div>}
      </aside>
      <div style={{ minWidth: 0 }}>
        <div className="topbar">
          <div className="crumb">{session?.tenant_name} / <b>{current ? `${current.requisition_code} · ${current.job_title}` : "New requisition"}</b></div>
          {session && <span className="badge">{standalone ? "Standalone, no HCM" : "PeopleCore linked"}</span>}
          <select aria-label="Signed in as" value={getActor()} onChange={(e) => switchActor(e.target.value)}>
            {actors.map((a) => <option key={a.user_id} value={a.user_id}>
              {a.tenant_id === "ten_carbon_bank" ? "Carbon Bank" : "Silico"} · {a.display_name}</option>)}
          </select>
        </div>
        {session && (session.circuit_open || session.llm_outage_simulated) && (
          <div className="banner warn">AI scoring paused. Deterministic keyword triage is active for {session.tenant_name} only.</div>)}
        {current?.status === "FROZEN" && (
          <div className="banner lock">Requisition frozen: approved terms were changed. Both approvers must sign again before screening continues.</div>)}
        {error && <div className="err" style={{ margin: 16 }}>{error}</div>}
        <main className="main">
          {creating && session && (
            <CreateRequisition session={session} onDone={(id) => { setCreating(false); setSel(id); setTab("approval"); refresh(); }} />)}
          {!creating && current && session && (<>
            <div className="row"><h2>{current.job_title}</h2><ReqStatus s={current.status} /></div>
            <div className="tabs">
              <button className={tab === "approval" ? "on" : ""} onClick={() => setTab("approval")}>{standalone ? "Requisition" : "Approval"}</button>
              <button className={tab === "screening" ? "on" : ""} onClick={() => setTab("screening")}>CV screening</button>
              <button className={tab === "share" ? "on" : ""} onClick={() => setTab("share")}>{standalone ? "Blind CV and client review" : "Shared reviews"}</button>
            </div>
            {tab === "approval" && <ApprovalsTab key={current.requisition_id + current.status} reqId={current.requisition_id} session={session} onChange={refresh} />}
            {tab === "screening" && <ScreeningTab req={current} session={session} onChange={refresh} />}
            {tab === "share" && <BlindShareTab req={current} session={session} />}
          </>)}
        </main>
      </div>
      {session && <TelemetryConsole key={session.actor_id} />}
    </div>
  );
}
