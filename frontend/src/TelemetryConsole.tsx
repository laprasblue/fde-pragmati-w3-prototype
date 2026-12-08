import { useEffect, useRef, useState } from "react";
import { api, sse } from "./api";

// Live Event Console (Artifact 12): shows the PII-free JSON events the prototype emits, plus leading indicators.
export default function TelemetryConsole() {
  const [open, setOpen] = useState(false);
  const [events, setEvents] = useState<any[]>([]);
  const [m, setM] = useState<Record<string, number | null>>({});
  const [view, setView] = useState<"events" | "metrics">("events");
  const body = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stop: (() => void) | undefined;
    api.get<any[]>("/telemetry").then((initial) => {
      setEvents(initial.slice(-100));
      const last = initial.length ? initial[initial.length - 1].event_id : 0;
      stop = sse(`/telemetry/stream?since_id=${last}`, (e) => setEvents((x) => [...x.slice(-199), e]));
    });
    return () => stop?.();
  }, []);
  useEffect(() => { if (open && view === "metrics") api.get<any>("/metrics").then(setM); }, [open, view, events.length]);
  useEffect(() => { if (body.current) body.current.scrollTop = body.current.scrollHeight; }, [events, open]);

  const latest = events[events.length - 1];
  return (
    <div className="console">
      <header onClick={() => setOpen(!open)}>
        <b>Telemetry {open ? "▾" : "▸"}</b>
        <span>{events.length} events (PII-free)</span>
        {latest && !open && <span className="n">last: {latest.event_name}</span>}
        <span style={{ flex: 1 }} />
        {open && (<>
          <button onClick={(e) => { e.stopPropagation(); setView("events"); }}>Events</button>
          <button onClick={(e) => { e.stopPropagation(); setView("metrics"); }}>Leading indicators</button>
        </>)}
      </header>
      {open && view === "events" && (
        <div className="body" ref={body}>
          {events.map((e) => (
            <div key={e.event_id} className="ev">
              <span className="t">{new Date(e.ts).toLocaleTimeString()} </span><span className="n">{e.event_name}</span>
              {e.ui_trigger ? ` ← ${e.ui_trigger}` : ""} {JSON.stringify({ tenant_context: e.tenant_context, properties: e.properties })}
            </div>))}
        </div>)}
      {open && view === "metrics" && (
        <div className="body" style={{ color: "#0f172a" }}>
          <div className="metrics" style={{ paddingTop: 6 }}>
            {Object.entries(m).map(([k, v]) => (
              <div key={k} className="metric"><div className="v">{v == null ? "–" : v}</div><div className="k">{k}</div></div>))}
          </div>
        </div>)}
    </div>
  );
}
