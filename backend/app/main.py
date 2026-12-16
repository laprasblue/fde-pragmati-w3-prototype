"""Pragmati TalentFlow W3 prototype API (FastAPI, Python 3.11 per Doc 5.1 stack).

Flows:
  F4  (shared)  async CV screening, full-doc, cached, 4-band HITL, recruiter override, RLS pool search
  CB-F1         decoupled requisition + parallel Branch Manager + Risk Committee approval DAG
  SI-F5         1-click blind CV + 72h scoped guest review link (shared Guest primitive)
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import audit, telemetry
from .anonymize import build_blind_profile, verify_profile
from .config import APPROVAL_SLA_HOURS, GUEST_LINK_HOURS, LOCK_REVIEW_HOURS, QUEUE_KEY
from .core import finops
from .core import screening as sc
from .core.embedding import embed
from .db import Ctx, raw, tx
from .ports import llm
from .ports.bench_erp import ICT, MockBenchErpAdapter
from .ports.position_budget import BudgetError, for_mode

app = FastAPI(title="Pragmati TalentFlow W3 Prototype", version="0.3.0")
API = "/api/v2"


# ------------------------------------------------------------------ errors
def err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     "trace_id": "tr-" + secrets.token_hex(4)})


@app.exception_handler(HTTPException)
async def http_exc(_: Request, exc: HTTPException):
    body = exc.detail if isinstance(exc.detail, dict) else {"error_code": "ERR", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=body)


# ------------------------------------------------------------------ auth (mock SSO)
def get_ctx(x_actor_id: Optional[str] = Header(default=None)) -> Ctx:
    if not x_actor_id:
        err(401, "ERR_NO_ACTOR", "Missing X-Actor-Id (mock SSO)")
    with raw() as cur:
        cur.execute("SELECT * FROM lookup_actor(%s)", (x_actor_id,))
        u = cur.fetchone()
    if not u:
        err(401, "ERR_UNKNOWN_ACTOR", "Unknown actor")
    return Ctx(tenant_id=u["tenant_id"], tenant_mode=u["tenant_mode"], actor_id=u["user_id"], actor_role=u["role"],
               client_pod_id=u["client_pod_id"], exec_comp_authorized=u["exec_comp_authorized"])


def _default(o):
    from decimal import Decimal
    return float(o) if isinstance(o, Decimal) else str(o)


def jsonable(rows):
    return json.loads(json.dumps(rows, default=_default))


@app.get(API + "/actors")
def actors():
    with raw() as cur:
        cur.execute("SELECT * FROM list_actors()")
        return cur.fetchall()


@app.get(API + "/session")
def session(ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("SELECT name, settings FROM tenants WHERE tenant_id=%s", (ctx.tenant_id,))
        t = cur.fetchone()
        cur.execute("SELECT display_name, has_paid_seat FROM users WHERE user_id=%s", (ctx.actor_id,))
        u = cur.fetchone()
    return {**ctx.__dict__, "tenant_name": t["name"], "settings": t["settings"],
            "display_name": u["display_name"],
            "has_paid_seat": u["has_paid_seat"],
            "llm_outage_simulated": bool(llm.r().exists(llm.outage_key(ctx.tenant_id))),
            "circuit_open": llm.CircuitBreaker(ctx.tenant_id).is_open()}


def _settings(cur, tenant_id: str) -> dict:
    cur.execute("SELECT settings FROM tenants WHERE tenant_id=%s", (tenant_id,))
    row = cur.fetchone()
    return (row and row["settings"]) or {}


# ================================================================== CB-F1 requisitions & approvals
class ReqIn(BaseModel):
    requisition_code: str
    job_title: str
    jd_text: str
    required_skills: List[str] = Field(default_factory=list)
    min_years: float = 0
    position_ref: Optional[str] = None      # hcm_coupled only
    client_pod_id: Optional[str] = None     # standalone only
    offer_salary_vnd: Optional[int] = None  # hcm_coupled only, checked against the budget band


@app.get(API + "/hcm/positions")
def hcm_positions(ctx: Ctx = Depends(get_ctx)):
    if ctx.tenant_mode != "hcm_coupled":
        return []
    with tx(ctx) as cur:
        cur.execute("SELECT p.position_id, p.title, p.budget_ledger_id, p.is_open, p.confidentiality_tier, "
                    "o.org_name FROM hcm_positions p JOIN hcm_org_units o USING (org_unit_id) "
                    "WHERE p.confidentiality_tier <> 'exec_band_L9' OR %s ORDER BY p.position_id",
                    (ctx.exec_comp_authorized,))
        return cur.fetchall()


def _activate_ready_tasks(cur, req_id: str):
    """Tasks whose dependencies are all APPROVED move WAITING -> PENDING (DAG)."""
    cur.execute("SELECT task_id, node_key, depends_on, status FROM approval_tasks WHERE requisition_id=%s", (req_id,))
    tasks = cur.fetchall()
    approved = {t["node_key"] for t in tasks if t["status"] == "APPROVED"}
    for t in tasks:
        if t["status"] == "WAITING" and set(t["depends_on"]) <= approved:
            cur.execute("UPDATE approval_tasks SET status='PENDING', due_at=now() + make_interval(hours => %s) "
                        "WHERE task_id=%s", (APPROVAL_SLA_HOURS, t["task_id"]))


@app.post(API + "/requisitions", status_code=201)
def create_requisition(body: ReqIn, ctx: Ctx = Depends(get_ctx)):
    adapter = for_mode(ctx.tenant_mode)
    pod = body.client_pod_id or ctx.client_pod_id
    with tx(ctx) as cur:
        try:
            check = adapter.check(cur, ctx.tenant_id, body.position_ref,
                                  pod if ctx.tenant_mode == "standalone" else None)
            check.update(adapter.check_offer(cur, body.position_ref, body.offer_salary_vnd))
        except BudgetError as e:
            telemetry.emit(ctx, "req.budget_checked", {"adapter": adapter.name, "ok": False, "error_code": e.code})
            err(422, e.code, str(e))
        cur.execute("SELECT policy_id FROM approval_policies WHERE tenant_id=%s LIMIT 1", (ctx.tenant_id,))
        pol = cur.fetchone()
        cur.execute(
            "INSERT INTO requisitions (tenant_id, requisition_code, job_title, jd_text, required_skills, min_years, "
            "client_pod_id, hcm_position_ref, hcm_org_unit_ref, budget_check, confidentiality_tier, approval_policy_id, "
            "status, created_by, offer_salary_vnd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING requisition_id",
            (ctx.tenant_id, body.requisition_code, body.job_title, body.jd_text,
             [s.strip() for s in body.required_skills if s.strip()], body.min_years,
             pod if ctx.tenant_mode == "standalone" else None, check.get("position_ref"), check.get("org_unit_ref"),
             json.dumps(check), check.get("confidentiality_tier", "standard"), pol and pol["policy_id"],
             "PENDING_APPROVAL" if pol else "OPEN", ctx.actor_id, body.offer_salary_vnd))
        req_id = cur.fetchone()["requisition_id"]
        n_tasks = 0
        if pol:
            cur.execute("SELECT dag FROM approval_policies WHERE policy_id=%s", (pol["policy_id"],))
            dag = cur.fetchone()["dag"]
            for node in dag["nodes"]:
                cur.execute("INSERT INTO approval_tasks (tenant_id, requisition_id, node_key, approver_role, status, "
                            "depends_on) VALUES (%s,%s,%s,%s,%s,%s)",
                            (ctx.tenant_id, req_id, node["key"], node["role"],
                             "WAITING" if node.get("depends_on") else "PENDING", node.get("depends_on", [])))
                n_tasks += 1
            cur.execute("UPDATE approval_tasks SET due_at = now() + make_interval(hours => %s) "
                        "WHERE requisition_id=%s AND status='PENDING'", (APPROVAL_SLA_HOURS, req_id))
        audit.write(cur, ctx, "requisition", req_id, "CREATED",
                    {"code": body.requisition_code, "adapter": adapter.name, "policy": pol and pol["policy_id"]})
    telemetry.emit(ctx, "req.budget_checked", {"adapter": adapter.name, "ok": True})
    telemetry.emit(ctx, "req.created", {"requisition_id": req_id, "tenant_mode": ctx.tenant_mode,
                                        "http_status": 201, "hcm_fk_required": False})
    if n_tasks:
        telemetry.emit(ctx, "approval.requested", {"requisition_id": req_id, "parallel_nodes": n_tasks,
                                                   "policy_id": pol["policy_id"]})
    return {"requisition_id": req_id, "status": "PENDING_APPROVAL" if pol else "OPEN", "budget_check": check}


@app.get(API + "/requisitions")
def list_requisitions(ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute(
            "SELECT r.requisition_id, r.requisition_code, r.job_title, r.status, r.client_pod_id, "
            "r.confidentiality_tier, r.created_at, "
            "(SELECT count(*) FROM applications a WHERE a.requisition_id=r.requisition_id) AS applications, "
            "(SELECT count(*) FROM approval_tasks t WHERE t.requisition_id=r.requisition_id AND t.status='PENDING') AS pending_approvals "
            "FROM requisitions r WHERE (%s::text IS NULL OR r.client_pod_id IS NULL OR r.client_pod_id=%s) "
            "ORDER BY r.created_at DESC", (ctx.client_pod_id, ctx.client_pod_id))
        return jsonable(cur.fetchall())


def _load_req(cur, req_id: str):
    cur.execute("SELECT * FROM requisitions WHERE requisition_id=%s", (req_id,))
    r = cur.fetchone()
    if not r:
        err(404, "ERR_NOT_FOUND", "Requisition not found or not visible for your role")
    return r


@app.get(API + "/requisitions/{req_id}")
def get_requisition(req_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        cur.execute("SELECT * FROM approval_tasks WHERE requisition_id=%s ORDER BY created_at, node_key", (req_id,))
        tasks = cur.fetchall()
        cur.execute("SELECT seq, entity_type, action, actor_id, actor_role, payload, hash, created_at FROM audit_log "
                    "WHERE entity_id=%s OR payload->>'requisition_id'=%s ORDER BY seq", (req_id, req_id))
        log = cur.fetchall()
        cur.execute("SELECT dag FROM approval_policies WHERE policy_id=%s", (r["approval_policy_id"],))
        pol = cur.fetchone()
    return jsonable({"requisition": r, "approval_tasks": tasks, "policy": pol and pol["dag"], "audit": log})


class ReqPatch(BaseModel):
    job_title: Optional[str] = None
    required_skills: Optional[List[str]] = None
    min_years: Optional[float] = None
    offer_salary_vnd: Optional[int] = None


def _freeze(cur, ctx: Ctx, r: dict, changes: dict):
    """v14.xlsm parity: editing what was approved re-locks the requisition and restarts the quorum."""
    reason = "Changed after approval: " + ", ".join(f"{k} {v[0]} -> {v[1]}" for k, v in changes.items())
    cur.execute("UPDATE requisitions SET status='FROZEN', frozen_reason=%s WHERE requisition_id=%s",
                (reason, r["requisition_id"]))
    cur.execute("UPDATE approval_tasks SET status=CASE WHEN depends_on='{}' THEN 'PENDING' ELSE 'WAITING' END, "
                "decided_at=NULL, decided_by=NULL, decided_via=NULL, decision_comment=NULL, escalated_at=NULL, "
                "created_at=now(), due_at=now() + make_interval(hours => %s) WHERE requisition_id=%s",
                (APPROVAL_SLA_HOURS, r["requisition_id"]))
    # links issued for the old terms must not approve the new ones
    cur.execute("UPDATE guest_links SET revoked_at=now() WHERE purpose='approval' AND revoked_at IS NULL "
                "AND scope->>'requisition_id'=%s", (r["requisition_id"],))
    audit.write(cur, ctx, "requisition", r["requisition_id"], "AUTO_FROZEN",
                {"changes": {k: {"from": v[0], "to": v[1]} for k, v in changes.items()}},
                actor_id="system:approval-engine", actor_role="system")


@app.patch(API + "/requisitions/{req_id}")
def patch_requisition(req_id: str, body: ReqPatch, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        new = {"job_title": body.job_title or r["job_title"],
               "required_skills": body.required_skills or r["required_skills"],
               "min_years": float(body.min_years if body.min_years is not None else r["min_years"]),
               "offer_salary_vnd": body.offer_salary_vnd or r["offer_salary_vnd"]}
        try:
            for_mode(ctx.tenant_mode).check_offer(cur, r["hcm_position_ref"], body.offer_salary_vnd)
        except BudgetError as e:
            telemetry.emit(ctx, "req.budget_checked", {"adapter": "PeopleCoreAdapter", "ok": False, "error_code": e.code})
            err(422, e.code, str(e))
        cur.execute("UPDATE requisitions SET job_title=%s, required_skills=%s, min_years=%s, offer_salary_vnd=%s "
                    "WHERE requisition_id=%s", (*new.values(), req_id))
        # Cosmetic title edits (case, punctuation) keep the approval; anything the approvers signed off does not.
        norm = lambda x: sc.jd_norm_hash(x, [], 0)  # noqa: E731
        changes = {k: (float(r[k]) if k == "min_years" else r[k], v) for k, v in new.items()
                   if (norm(r[k]) != norm(v) if k == "job_title" else
                       float(r[k]) != v if k == "min_years" else r[k] != v)}
        cur.execute("SELECT count(*) AS n FROM approval_tasks WHERE requisition_id=%s AND status='APPROVED'", (req_id,))
        frozen = bool(changes) and cur.fetchone()["n"] > 0
        if frozen:
            _freeze(cur, ctx, r, changes)
        audit.write(cur, ctx, "requisition", req_id, "JD_EDITED", body.model_dump(exclude_none=True))
    if frozen:
        telemetry.emit(ctx, "req.frozen", {"requisition_id": req_id, "fields": sorted(changes)})
    return {"ok": True, "frozen": frozen}


class Decision(BaseModel):
    decision: str       # APPROVE | REJECT
    comment: Optional[str] = None


def _decide(cur, ctx: Ctx, task_id: str, body: Decision, via: str, actor_id: str, actor_role: str):
    if body.decision not in ("APPROVE", "REJECT"):
        err(400, "ERR_BAD_DECISION", "decision must be APPROVE or REJECT")
    if body.decision == "REJECT" and len((body.comment or "").strip()) < 20:
        err(400, "ERR_REASON_REQUIRED", "Rejection needs a reason of at least 20 characters")
    cur.execute("SELECT * FROM approval_tasks WHERE task_id=%s FOR UPDATE", (task_id,))
    t = cur.fetchone()
    if not t:
        err(404, "ERR_NOT_FOUND", "Approval task not found")
    if t["status"] != "PENDING":
        err(409, "ERR_ALREADY_DECIDED", f"Task is {t['status']}")
    status = "APPROVED" if body.decision == "APPROVE" else "REJECTED"
    cur.execute("UPDATE approval_tasks SET status=%s, decided_at=now(), decided_by=%s, decided_via=%s, "
                "decision_comment=%s WHERE task_id=%s RETURNING extract(epoch from (now()-created_at))/3600 AS hrs",
                (status, actor_id, via, body.comment, task_id))
    hrs = float(cur.fetchone()["hrs"])
    h = audit.write(cur, ctx, "approval_task", task_id, status,
                    {"requisition_id": t["requisition_id"], "node": t["node_key"], "via": via},
                    actor_id=actor_id, actor_role=actor_role)
    req_status = None
    if status == "REJECTED":
        req_status = "REJECTED"
    else:
        _activate_ready_tasks(cur, t["requisition_id"])
        cur.execute("SELECT count(*) FILTER (WHERE status<>'APPROVED') AS open FROM approval_tasks "
                    "WHERE requisition_id=%s", (t["requisition_id"],))
        if cur.fetchone()["open"] == 0:
            req_status = "OPEN"
    if req_status:
        cur.execute("UPDATE requisitions SET status=%s, frozen_reason=NULL WHERE requisition_id=%s RETURNING "
                    "extract(epoch from (now()-created_at))/3600 AS hrs", (req_status, t["requisition_id"]))
        cycle = float(cur.fetchone()["hrs"])
        audit.write(cur, ctx, "requisition", t["requisition_id"], "QUORUM_" + req_status, {},
                    actor_id="system:approval-engine", actor_role="system")
    else:
        cycle = None
    return t, status, h, hrs, req_status, cycle


@app.post(API + "/approvals/{task_id}/decide")
def decide_in_app(task_id: str, body: Decision, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("SELECT approver_role FROM approval_tasks WHERE task_id=%s", (task_id,))
        t = cur.fetchone()
        if not t:
            err(404, "ERR_NOT_FOUND", "Approval task not found")
        if t["approver_role"] != ctx.actor_role:
            err(403, "ERR_WRONG_APPROVER", f"This step needs role {t['approver_role']}")
        cur.execute("SELECT has_paid_seat FROM users WHERE user_id=%s", (ctx.actor_id,))
        if not cur.fetchone()["has_paid_seat"]:
            err(403, "ERR_USE_GUEST_LINK", "No workbench seat: approve through the secure guest link instead")
        task, status, h, hrs, req_status, cycle = _decide(cur, ctx, task_id, body, "in_app", ctx.actor_id, ctx.actor_role)
    _emit_decision(ctx, task, status, "in_app", hrs, req_status, cycle)
    return {"status": status, "decision_hash": h, "requisition_status": req_status}


def _emit_decision(ctx, task, status, via, hrs, req_status, cycle, tenant_override=None):
    telemetry.emit(ctx, "approval.decided", {"requisition_id": task["requisition_id"], "node": task["node_key"],
                                             "decision": status, "via": via, "hours_to_decide": round(hrs, 2)},
                   tenant_override=tenant_override)
    if req_status:
        telemetry.emit(ctx, "approval.quorum_reached", {"requisition_id": task["requisition_id"],
                                                        "outcome": req_status, "cycle_hours": round(cycle, 2),
                                                        "excel_touches": 0}, tenant_override=tenant_override)


# ------------------------------------------------------------------ guest links (shared primitive)
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_link(cur, ctx: Ctx, purpose: str, scope: dict, label: str):
    token = secrets.token_urlsafe(24)
    cur.execute("INSERT INTO guest_links (tenant_id, purpose, scope, reviewer_label, token_hash, expires_at, created_by) "
                "VALUES (%s,%s,%s,%s,%s, now() + make_interval(hours => %s), %s) RETURNING link_id, expires_at",
                (ctx.tenant_id, purpose, json.dumps(scope), label, _token_hash(token), GUEST_LINK_HOURS, ctx.actor_id))
    row = cur.fetchone()
    audit.write(cur, ctx, "guest_link", row["link_id"], "CREATED", {"purpose": purpose, **scope, "label": label})
    return token, row


class GuestLinkIn(BaseModel):
    reviewer_label: str = "Operational Risk Committee"


@app.post(API + "/approvals/{task_id}/guest-link")
def approval_guest_link(task_id: str, body: GuestLinkIn, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("SELECT * FROM approval_tasks WHERE task_id=%s", (task_id,))
        t = cur.fetchone()
        if not t or t["status"] != "PENDING":
            err(409, "ERR_TASK_NOT_PENDING", "Only pending approval steps can be shared")
        token, row = _new_link(cur, ctx, "approval", {"task_id": task_id, "requisition_id": t["requisition_id"]},
                               body.reviewer_label)
    telemetry.emit(ctx, "guest.link_created", {"purpose": "approval", "link_id": row["link_id"],
                                               "expires_hours": GUEST_LINK_HOURS, "hcm_seat_required": False})
    return {"link_id": row["link_id"], "token": token, "url": f"/guest/{token}", "expires_at": str(row["expires_at"])}


class SlaTick(BaseModel):
    simulate_hours_ahead: float = 0


@app.post(API + "/admin/sla-tick")
def sla_tick(body: SlaTick, ctx: Ctx = Depends(get_ctx)):
    """Escalate PENDING tasks past their 48h SLA (cron in prod; manual tick for the demo)."""
    with tx(ctx) as cur:
        cur.execute("SELECT task_id, requisition_id, node_key FROM approval_tasks WHERE status='PENDING' "
                    "AND escalated_at IS NULL AND due_at < now() + make_interval(secs => %s)",
                    (body.simulate_hours_ahead * 3600,))
        rows = cur.fetchall()
        for t in rows:
            cur.execute("UPDATE approval_tasks SET escalated_at=now() WHERE task_id=%s", (t["task_id"],))
            audit.write(cur, ctx, "approval_task", t["task_id"], "ESCALATED",
                        {"requisition_id": t["requisition_id"], "node": t["node_key"], "rule": "48h SLA"},
                        actor_id="system:sla-timer", actor_role="system")
    for t in rows:
        telemetry.emit(ctx, "approval.escalated", {"requisition_id": t["requisition_id"], "node": t["node_key"],
                                                   "channel": "in_app+email"})
    return {"escalated": len(rows)}


@app.get(API + "/requisitions/{req_id}/audit-bundle")
def audit_bundle(req_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute("SELECT * FROM audit_log ORDER BY seq")
        chain = cur.fetchall()
    v = audit.verify_chain(chain)
    mine = [r for r in chain if r["entity_id"] == req_id or (r["payload"] or {}).get("requisition_id") == req_id]
    return jsonable({"standard": "SBV 7-year retention bundle (prototype)", "requisition_id": req_id,
                     "chain_verification": v, "entries": mine})


# ================================================================== F4 screening
def _cost_guard(ctx: Ctx, digests: List[str], confirm: bool) -> dict:
    """Carbon Bank: confirm before spending more than $0.25. Silico: same estimate, no pop-up (tenant setting)."""
    est = finops.estimate(llm.r(), ctx.tenant_id, digests)
    with tx(ctx) as cur:
        mode = _settings(cur, ctx.tenant_id).get("cost_guard", "confirm")
    est["mode"] = mode
    if est["over_threshold"] and mode == "confirm":
        props = {k: est[k] for k in ("cached", "fresh", "estimated_cost_usd")}
        if not confirm:
            telemetry.emit(ctx, "finops.confirm_required", props)
            raise HTTPException(status_code=409, detail={
                "error_code": "ERR_COST_CONFIRM", "estimate": est,
                "message": f"{est['fresh']} new CVs, estimated ${est['estimated_cost_usd']:.2f}. Confirm to continue."})
        telemetry.emit(ctx, "finops.batch_confirmed", props)
    return est


def _enqueue(ctx: Ctx, req_id: str, app_ids: List[str], t0: float):
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        jd = sc.jd_norm_hash(r["job_title"], r["required_skills"], float(r["min_years"]))
        cur.execute("INSERT INTO screening_runs (tenant_id, requisition_id, jd_hash, total, created_by) "
                    "VALUES (%s,%s,%s,%s,%s) RETURNING run_id", (ctx.tenant_id, req_id, jd, len(app_ids), ctx.actor_id))
        run_id = cur.fetchone()["run_id"]
    p = llm.r().pipeline()
    for a in app_ids:
        p.lpush(QUEUE_KEY, json.dumps({"run_id": run_id, "application_id": a, "tenant_id": ctx.tenant_id,
                                       "tenant_mode": ctx.tenant_mode}))
    p.execute()
    ack_ms = int((time.perf_counter() - t0) * 1000)
    with tx(ctx) as cur:
        cur.execute("UPDATE screening_runs SET ack_ms=%s WHERE run_id=%s", (ack_ms, run_id))
    telemetry.emit(ctx, "screening.batch_acked", {"run_id": run_id, "cv_count": len(app_ids), "ack_ms": ack_ms,
                                                  "http_status": 202})
    return {"run_id": run_id, "queued": len(app_ids), "ack_ms": ack_ms, "status": "QUEUED",
            "message": f"Batch queued ({len(app_ids)} CVs). Results stream in; safe to navigate away."}


def _name_from_filename(fn: str) -> str:
    base = re.sub(r"\.pdf$", "", fn, flags=re.I)
    base = re.sub(r"^\d+[_\-\s]*", "", base)
    return re.sub(r"[_\-]+", " ", base).strip() or "Unnamed candidate"


@app.post(API + "/requisitions/{req_id}/cvs", status_code=202)
async def upload_cvs(req_id: str, files: List[UploadFile] = File(...), confirm_spend: bool = False,
                     ctx: Ctx = Depends(get_ctx)):
    t0 = time.perf_counter()
    if len(files) > 150:
        err(413, "ERR_BATCH_TOO_LARGE", "Max 150 CVs per batch")
    blobs = [(f.filename, await f.read()) for f in files]
    app_ids = []
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        if r["status"] != "OPEN":
            err(409, "ERR_REQ_NOT_OPEN", "Requisition must be approved (OPEN) before screening")
    est = _cost_guard(ctx, [hashlib.sha256(d).hexdigest() for _, d in blobs], confirm_spend)
    with tx(ctx) as cur:
        for fn, data in blobs:
            digest = hashlib.sha256(data).hexdigest()
            cand_id = "CAND-" + hashlib.sha256((ctx.tenant_id + digest).encode()).hexdigest()[:10]  # tenant-scoped
            cur.execute("INSERT INTO candidates (candidate_id, tenant_id, client_pod_id, full_name) VALUES (%s,%s,%s,%s) "
                        "ON CONFLICT (candidate_id) DO NOTHING",
                        (cand_id, ctx.tenant_id, r["client_pod_id"], _name_from_filename(fn)))
            cur.execute("INSERT INTO documents (tenant_id, candidate_id, filename, sha256, content) "
                        "VALUES (%s,%s,%s,%s,%s) RETURNING doc_id", (ctx.tenant_id, cand_id, fn, digest, data))
            doc_id = cur.fetchone()["doc_id"]
            cur.execute("INSERT INTO applications (tenant_id, requisition_id, candidate_id, doc_id, client_pod_id) "
                        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (requisition_id, candidate_id) "
                        "DO UPDATE SET doc_id=EXCLUDED.doc_id RETURNING application_id",
                        (ctx.tenant_id, req_id, cand_id, doc_id, r["client_pod_id"]))
            app_ids.append(cur.fetchone()["application_id"])
    telemetry.emit(ctx, "screening.batch_submitted", {"requisition_id": req_id, "cv_count": len(app_ids),
                                                      "source": "upload"}, ui_trigger="AsyncBatchDrawer.upload")
    unique = list(dict.fromkeys(app_ids))
    out = _enqueue(ctx, req_id, unique, t0)
    out["estimate"] = est
    out["duplicates_merged"] = len(app_ids) - len(unique)   # same CV from two job boards -> one application
    return out


@app.post(API + "/requisitions/{req_id}/screening-runs", status_code=202)
def rerun(req_id: str, confirm_spend: bool = False, ctx: Ctx = Depends(get_ctx)):
    t0 = time.perf_counter()
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        if r["status"] != "OPEN":
            err(409, "ERR_REQ_NOT_OPEN", "Requisition must be approved (OPEN) before screening")
        cur.execute("SELECT a.application_id, d.sha256 FROM applications a JOIN documents d USING (doc_id) "
                    "WHERE a.requisition_id=%s", (req_id,))
        rows = cur.fetchall()
        ids = [x["application_id"] for x in rows]
    if not ids:
        err(400, "ERR_NO_CVS", "No CVs uploaded yet")
    est = _cost_guard(ctx, [x["sha256"] for x in rows], confirm_spend)
    telemetry.emit(ctx, "screening.batch_submitted", {"requisition_id": req_id, "cv_count": len(ids),
                                                      "source": "rerun"}, ui_trigger="AsyncBatchDrawer.rerun")
    return {**_enqueue(ctx, req_id, ids, t0), "estimate": est}


def _run_state(ctx, run_id):
    with tx(ctx) as cur:
        cur.execute("SELECT * FROM screening_runs WHERE run_id=%s", (run_id,))
        r = cur.fetchone()
    if not r:
        err(404, "ERR_NOT_FOUND", "Run not found")
    return jsonable(r)


@app.get(API + "/screening-runs/{run_id}")
def run_state(run_id: str, ctx: Ctx = Depends(get_ctx)):
    return _run_state(ctx, run_id)


@app.get(API + "/screening-runs/{run_id}/stream")
async def run_stream(run_id: str, actor: str):
    """SSE progress (VDI-safe: one connection, server pushes deltas; no client polling)."""
    ctx = get_ctx(actor)

    async def gen():
        last = None
        for _ in range(600):
            s = await asyncio.to_thread(_run_state, ctx, run_id)
            key = (s["done"], s["failed"], s["status"])
            if key != last:
                yield f"data: {json.dumps(s)}\n\n"
                last = key
            if s["status"] == "DONE":
                break
            await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get(API + "/requisitions/{req_id}/runs")
def list_runs(req_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute("SELECT * FROM screening_runs WHERE requisition_id=%s ORDER BY created_at DESC LIMIT 10", (req_id,))
        return jsonable(cur.fetchall())


@app.get(API + "/requisitions/{req_id}/applications")
def list_applications(req_id: str, offset: int = 0, limit: int = 50, ctx: Ctx = Depends(get_ctx)):
    limit = min(limit, 50)   # VDI budget: max 50 DOM rows per page
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute(
            "SELECT a.application_id, a.candidate_id, c.full_name, a.status, a.status_source, a.status_reason, "
            "a.status_by, a.status_at, e.score, e.band, e.ai_suggestion, e.legacy_score_4096, e.pages_total, "
            "e.pages_parsed, e.chars_parsed, e.partial_extraction, e.years_exp, e.extraction_cache_hit, "
            "e.score_cache_hit, e.fallback, e.injection_flag, e.error, e.cost_usd, e.ocr_pages, a.doc_id, "
            "c.source_type, c.bench_rolloff_date, c.global_lock_status, c.lock_review_at, "
            "EXISTS (SELECT 1 FROM ats_pod_submittals s WHERE s.submittal_id=c.lock_submittal_id) AS locked_by_my_pod, "
            "(SELECT s.submittal_status FROM ats_pod_submittals s WHERE s.requisition_id=a.requisition_id "
            "AND s.candidate_id=a.candidate_id) AS submittal_status, "
            "count(*) OVER () AS total_rows "
            "FROM applications a JOIN candidates c USING (candidate_id) "
            "LEFT JOIN evaluations e ON e.eval_id = a.latest_eval_id WHERE a.requisition_id=%s "
            "ORDER BY e.score DESC NULLS LAST, c.full_name OFFSET %s LIMIT %s", (req_id, offset, limit))
        return jsonable(cur.fetchall())


@app.get(API + "/applications/{app_id}")
def get_application(app_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("SELECT a.*, c.full_name FROM applications a JOIN candidates c USING (candidate_id) "
                    "WHERE application_id=%s", (app_id,))
        a = cur.fetchone()
        if not a:
            err(404, "ERR_NOT_FOUND", "Application not found")
        cur.execute("SELECT * FROM evaluations WHERE eval_id=%s", (a["latest_eval_id"],))
        e = cur.fetchone()
        cur.execute("SELECT seq, action, actor_id, actor_role, payload, created_at FROM audit_log "
                    "WHERE entity_id=%s ORDER BY seq", (app_id,))
        hist = cur.fetchall()
    return jsonable({"application": a, "evaluation": e, "history": hist})


class StatusIn(BaseModel):
    status: str                 # PASS | HOLD | REJECT
    reason: Optional[str] = None
    reason_code: Optional[str] = None


REJECT_CODES = {"SKILL_GAP", "EXPERIENCE_GAP", "LOCATION", "SALARY_MISMATCH", "DUPLICATE", "WITHDRAWN", "OTHER"}


@app.post(API + "/applications/{app_id}/status")
def set_status(app_id: str, body: StatusIn, ctx: Ctx = Depends(get_ctx)):
    """Recruiter is the final decision maker. Overrides against the AI band need a >=20-char reason."""
    if body.status not in ("PASS", "HOLD", "REJECT"):
        err(400, "ERR_BAD_STATUS", "status must be PASS, HOLD or REJECT")
    with tx(ctx) as cur:
        cur.execute("SELECT a.*, e.band, e.ai_suggestion, e.partial_extraction FROM applications a "
                    "LEFT JOIN evaluations e ON e.eval_id=a.latest_eval_id WHERE a.application_id=%s FOR UPDATE OF a",
                    (app_id,))
        a = cur.fetchone()
        if not a:
            err(404, "ERR_NOT_FOUND", "Application not found")
        override = ((body.status == "PASS" and a["band"] in ("C", "D")) or
                    (body.status == "REJECT" and a["band"] in ("A", "B")))
        reason = (body.reason or "").strip()
        if body.status == "REJECT" and body.reason_code not in REJECT_CODES:
            err(400, "ERR_REASON_CODE_REQUIRED", f"Rejection needs a reason code: {sorted(REJECT_CODES)}")
        if override and len(reason) < 20:
            err(400, "ERR_OVERRIDE_REASON", "Overriding the AI band needs a reason of at least 20 characters")
        source = "RECRUITER_OVERRIDE" if override else "RECRUITER"
        cur.execute("UPDATE applications SET status=%s, status_source=%s, status_reason=%s, status_by=%s, "
                    "status_at=now() WHERE application_id=%s",
                    (body.status, source, reason or body.reason_code, ctx.actor_id, app_id))
        audit.write(cur, ctx, "application", app_id, "STATUS_" + body.status,
                    {"requisition_id": a["requisition_id"], "from": a["status"], "ai_band": a["band"],
                     "ai_suggestion": a["ai_suggestion"], "override": override, "reason_code": body.reason_code,
                     "reason": reason})
    telemetry.emit(ctx, "screening.status_changed", {"requisition_id": a["requisition_id"], "to": body.status,
                                                     "ai_band": a["band"], "override": override},
                   ui_trigger="AI-EvidenceCard.status")
    if override:
        telemetry.emit(ctx, "screening.override_logged", {"requisition_id": a["requisition_id"],
                                                          "ai_band": a["band"], "to": body.status})
    return {"status": body.status, "override": override, "status_source": source}


@app.post(API + "/requisitions/{req_id}/accept-band-a")
def accept_band_a(req_id: str, ctx: Ctx = Depends(get_ctx)):
    """Bulk-confirm AI PASS suggestions (Band A, full extraction). Never bulk-rejects."""
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute("SELECT a.application_id FROM applications a JOIN evaluations e ON e.eval_id=a.latest_eval_id "
                    "WHERE a.requisition_id=%s AND a.status='NEW' AND e.ai_suggestion='PASS'", (req_id,))
        ids = [x["application_id"] for x in cur.fetchall()]
        for i in ids:
            cur.execute("UPDATE applications SET status='PASS', status_source='AI_SUGGESTION_ACCEPTED', "
                        "status_by=%s, status_at=now() WHERE application_id=%s", (ctx.actor_id, i))
            audit.write(cur, ctx, "application", i, "STATUS_PASS",
                        {"requisition_id": req_id, "source": "AI_SUGGESTION_ACCEPTED", "ai_band": "A"})
    telemetry.emit(ctx, "screening.status_changed", {"requisition_id": req_id, "to": "PASS", "bulk_count": len(ids),
                                                     "ai_band": "A", "override": False},
                   ui_trigger="AsyncBatchDrawer.acceptBandA")
    return {"accepted": len(ids)}


@app.get(API + "/documents/{doc_id}")
def get_document(doc_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("SELECT filename, content FROM documents WHERE doc_id=%s", (doc_id,))
        d = cur.fetchone()
    if not d:
        err(404, "ERR_NOT_FOUND", "Document not found")
    return Response(bytes(d["content"]), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{d["filename"]}"'})


class SearchIn(BaseModel):
    query: str
    top_k: int = 8


@app.post(API + "/pool/search")
def pool_search(body: SearchIn, ctx: Ctx = Depends(get_ctx)):
    """Semantic search over the talent pool. RLS filters tenant/tier/pod BEFORE the cosine scan."""
    vec = embed(body.query)
    with tx(ctx) as cur:
        cur.execute("SELECT chunk_id, client_pod_id, confidentiality_tier, exclusivity_lock, chunk_text, "
                    "1 - (embedding <=> %s::vector) AS similarity FROM candidate_skill_chunks "
                    "ORDER BY embedding <=> %s::vector LIMIT %s", (vec, vec, min(body.top_k, 25)))
        rows = cur.fetchall()
    telemetry.emit(ctx, "pool.search_executed", {"results": len(rows), "rls": "tenant+tier+pod",
                                                 "exec_scope": ctx.exec_comp_authorized})
    return jsonable({"security_context": {"tenant_id": ctx.tenant_id, "client_pod_id": ctx.client_pod_id,
                                          "exec_comp_authorized": ctx.exec_comp_authorized,
                                          "enforced_by": "PostgreSQL RLS (FORCE) before cosine scan"},
                     "chunks": rows})


class OutageIn(BaseModel):
    on: bool


@app.post(API + "/admin/simulate-llm-outage")
def simulate_outage(body: OutageIn, ctx: Ctx = Depends(get_ctx)):
    k = llm.outage_key(ctx.tenant_id)
    if body.on:
        llm.r().set(k, "1", ex=3600)
    else:
        llm.r().delete(k)
        llm.CircuitBreaker(ctx.tenant_id).reset()
    return {"llm_outage_simulated": body.on}


# ================================================================== multi-pod submittals & blind lock (Silico)
STAGE_LOCK = {"INTERVIEW_FINAL": "SOFT_LOCKED", "OFFER_ACCEPTED": "HARD_LOCKED", "PLACED": "PLACED"}
LOCK_MESSAGE = f"Unavailable - locked by another active delivery pod (ETA review: {LOCK_REVIEW_HOURS}h)"


class StageIn(BaseModel):
    stage: str          # SUBMITTED | INTERVIEW_FINAL | OFFER_ACCEPTED | PLACED | WITHDRAWN


@app.post(API + "/applications/{app_id}/submittal")
def set_submittal(app_id: str, body: StageIn, ctx: Ctx = Depends(get_ctx)):
    """Move a pod's submittal. The lock lives on the shared candidate; RLS hides which pod holds it."""
    if body.stage not in ("SUBMITTED", "INTERVIEW_FINAL", "OFFER_ACCEPTED", "PLACED", "WITHDRAWN"):
        err(400, "ERR_BAD_STAGE", "Unknown submittal stage")
    event = None
    with tx(ctx) as cur:
        cur.execute("SELECT a.candidate_id, a.requisition_id, r.client_pod_id FROM applications a "
                    "JOIN requisitions r USING (requisition_id) WHERE a.application_id=%s", (app_id,))
        a = cur.fetchone()
        if not a:
            err(404, "ERR_NOT_FOUND", "Application not found")
        if not a["client_pod_id"]:
            err(409, "ERR_NO_POD", "Pod submittals only apply to client-pod requisitions")
        cur.execute("SELECT global_lock_status, lock_submittal_id FROM candidates WHERE candidate_id=%s FOR UPDATE",
                    (a["candidate_id"],))                       # two pods racing are serialised here
        c = cur.fetchone()
        cur.execute("SELECT submittal_id FROM ats_pod_submittals WHERE requisition_id=%s AND candidate_id=%s",
                    (a["requisition_id"], a["candidate_id"]))
        mine = cur.fetchone()
        holds = bool(mine) and mine["submittal_id"] == c["lock_submittal_id"]
        blocked = c["global_lock_status"] != "AVAILABLE" and not holds and body.stage != "WITHDRAWN"
        if not blocked:
            cur.execute("INSERT INTO ats_pod_submittals (tenant_id, candidate_id, requisition_id, client_pod_id, "
                        "submittal_status, created_by) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (requisition_id, candidate_id) "
                        "DO UPDATE SET submittal_status=EXCLUDED.submittal_status, updated_at=now(), withdrawn_reason=NULL "
                        "RETURNING submittal_id", (ctx.tenant_id, a["candidate_id"], a["requisition_id"],
                                                   a["client_pod_id"], body.stage, ctx.actor_id))
            sid = cur.fetchone()["submittal_id"]
            lock = STAGE_LOCK.get(body.stage, "AVAILABLE")
            if lock != "AVAILABLE" or holds:
                cur.execute("UPDATE candidates SET global_lock_status=%s, lock_submittal_id=%s, lock_review_at="
                            "CASE WHEN %s THEN now() + make_interval(hours => %s) END WHERE candidate_id=%s",
                            (lock, sid if lock != "AVAILABLE" else None, lock != "AVAILABLE", LOCK_REVIEW_HOURS,
                             a["candidate_id"]))
            audit.write(cur, ctx, "submittal", sid, body.stage, {"requisition_id": a["requisition_id"],
                                                                 "application_id": app_id, "lock": lock})
            if body.stage == "PLACED":
                cur.execute("INSERT INTO outbox_events (tenant_id, event_type, idempotency_key, payload) VALUES "
                            "(%s,'candidate.placed',%s,%s) ON CONFLICT (tenant_id, idempotency_key) DO NOTHING "
                            "RETURNING event_id", (ctx.tenant_id, f"placed:{sid}",
                                                   json.dumps({"candidate_id": a["candidate_id"], "submittal_id": sid})))
                row = cur.fetchone()
                event = row and row["event_id"]
    if blocked:
        telemetry.emit(ctx, "pod.collision_blocked", {"lock": c["global_lock_status"], "attempted_stage": body.stage,
                                                      "rival_pod_disclosed": False})
        err(409, "ERR_CANDIDATE_LOCKED", LOCK_MESSAGE)
    withdrawn = 0
    if body.stage == "PLACED":
        # System scope (no pod): close competing pitches in other pods without telling them who won.
        with tx(Ctx(ctx.tenant_id, ctx.tenant_mode, "system:pod-lock", "system")) as cur:
            cur.execute("UPDATE ats_pod_submittals SET submittal_status='WITHDRAWN', updated_at=now(), "
                        "withdrawn_reason='Candidate placed elsewhere' WHERE candidate_id=%s AND submittal_id<>%s "
                        "AND submittal_status<>'WITHDRAWN'", (a["candidate_id"], sid))
            withdrawn = cur.rowcount
    telemetry.emit(ctx, "pod.submittal_changed", {"stage": body.stage, "lock": lock, "competing_closed": withdrawn})
    out = {"submittal_id": sid, "stage": body.stage, "lock": lock, "competing_closed": withdrawn}
    if event:
        out["erp"] = _dispatch_outbox(ctx)
    return out


def _dispatch_outbox(ctx: Ctx, now: Optional[datetime] = None) -> List[dict]:
    """Deliver pending events. Held events stay in the outbox, so the ERP night lock never loses a placement."""
    erp, out = MockBenchErpAdapter(llm.r()), []
    with tx(ctx) as cur:
        cur.execute("SELECT * FROM outbox_events WHERE status<>'DELIVERED' ORDER BY created_at FOR UPDATE SKIP LOCKED")
        for e in cur.fetchall():
            t0 = time.perf_counter()
            res = erp.deliver(e, now)
            ms = int((time.perf_counter() - t0) * 1000)
            cur.execute("UPDATE outbox_events SET status=%s, last_result=%s, attempts=attempts+1, latency_ms=%s "
                        "WHERE event_id=%s", (res["status"], res["result"], ms, e["event_id"]))
            out.append({"event_id": e["event_id"], **res, "latency_ms": ms})
    for o in out:
        telemetry.emit(ctx, "outbox.delivered" if o["status"] == "DELIVERED" else "outbox.held",
                       {"event_id": o["event_id"], "latency_ms": o["latency_ms"]})
    return out


class DispatchIn(BaseModel):
    simulate_ict: Optional[str] = None      # "HH:MM", demo/test only


@app.post(API + "/admin/outbox-dispatch")
def outbox_dispatch(body: DispatchIn, ctx: Ctx = Depends(get_ctx)):
    now = None
    if body.simulate_ict:
        h, m = map(int, body.simulate_ict.split(":"))
        now = datetime.now(ICT).replace(hour=h, minute=m)
    return _dispatch_outbox(ctx, now)


# ================================================================== SI-F5 blind CV + client review
@app.post(API + "/applications/{app_id}/blind-profile", status_code=201)
def make_blind_profile(app_id: str, ctx: Ctx = Depends(get_ctx)):
    t0 = time.perf_counter()
    with tx(ctx) as cur:
        cur.execute("SELECT a.*, c.full_name, d.content, r.client_pod_id AS req_pod, r.requisition_code "
                    "FROM applications a JOIN candidates c USING (candidate_id) JOIN documents d ON d.doc_id=a.doc_id "
                    "JOIN requisitions r ON r.requisition_id=a.requisition_id WHERE a.application_id=%s", (app_id,))
        a = cur.fetchone()
        if not a:
            err(404, "ERR_NOT_FOUND", "Application not found")
        if a["status"] not in ("PASS", "HOLD"):
            err(409, "ERR_STATUS", "Only PASS/HOLD candidates can be packaged for a client")
        cur.execute("SELECT * FROM evaluations WHERE eval_id=%s", (a["latest_eval_id"],))
        e = jsonable(cur.fetchone())
        cur.execute("SELECT count(*) AS n FROM blind_profiles bp JOIN applications x USING (application_id) "
                    "WHERE x.requisition_id=%s", (a["requisition_id"],))
        n = cur.fetchone()["n"] + 1
        alias = f"Candidate {a['requisition_code'].split('-')[-1]}-{n:02d}"
        content = build_blind_profile(bytes(a["content"]), a["full_name"], alias, e)
        findings = verify_profile(content, a["full_name"])
        status = "READY" if not findings else "BLOCKED_RESIDUAL_PII"
        cur.execute("INSERT INTO blind_profiles (tenant_id, application_id, alias, content, residual_findings, status, "
                    "created_by) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING profile_id",
                    (ctx.tenant_id, app_id, alias, json.dumps(content), json.dumps(findings), status, ctx.actor_id))
        pid = cur.fetchone()["profile_id"]
        audit.write(cur, ctx, "blind_profile", pid, "GENERATED",
                    {"requisition_id": a["requisition_id"], "application_id": app_id, "status": status,
                     "pii_items_masked": content["masking_report"]["total"]})
    dur = round(time.perf_counter() - t0, 3)
    telemetry.emit(ctx, "anon.profile_generated", {"profile_id": pid, "duration_sec": dur, "status": status,
                                                   "pii_items_masked": content["masking_report"]["total"],
                                                   "manual_word_minutes_baseline": "20-40"},
                   ui_trigger="BlindCV.generate")
    if findings:
        telemetry.emit(ctx, "anon.export_blocked", {"profile_id": pid, "residual_kinds": [f["kind"] for f in findings]})
    return {"profile_id": pid, "alias": alias, "status": status, "residual_findings": findings, "content": content,
            "duration_sec": dur}


class ProfileEdit(BaseModel):
    summary: str


@app.patch(API + "/blind-profiles/{pid}")
def edit_blind_profile(pid: str, body: ProfileEdit, ctx: Ctx = Depends(get_ctx)):
    """Recruiter edits the summary; every edit is re-scanned (manual edits are where leaks happen)."""
    with tx(ctx) as cur:
        cur.execute("SELECT bp.*, c.full_name FROM blind_profiles bp JOIN applications a USING (application_id) "
                    "JOIN candidates c USING (candidate_id) WHERE profile_id=%s", (pid,))
        p = cur.fetchone()
        if not p:
            err(404, "ERR_NOT_FOUND", "Profile not found")
        content = p["content"]
        content["summary"] = body.summary
        findings = verify_profile(content, p["full_name"])
        status = "READY" if not findings else "BLOCKED_RESIDUAL_PII"
        cur.execute("UPDATE blind_profiles SET content=%s, residual_findings=%s, status=%s WHERE profile_id=%s",
                    (json.dumps(content), json.dumps(findings), status, pid))
        audit.write(cur, ctx, "blind_profile", pid, "EDITED", {"status": status})
    if findings:
        telemetry.emit(ctx, "anon.export_blocked", {"profile_id": pid, "residual_kinds": [f["kind"] for f in findings]})
    return {"status": status, "residual_findings": findings, "content": content}


@app.get(API + "/requisitions/{req_id}/blind-profiles")
def list_blind_profiles(req_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute("SELECT bp.profile_id, bp.alias, bp.status, bp.residual_findings, bp.content, bp.application_id, "
                    "bp.created_at FROM blind_profiles bp JOIN applications a USING (application_id) "
                    "WHERE a.requisition_id=%s ORDER BY bp.created_at", (req_id,))
        return jsonable(cur.fetchall())


class ClientLinkIn(BaseModel):
    profile_ids: List[str]
    reviewer_label: str = "Client hiring lead"


@app.post(API + "/requisitions/{req_id}/client-review-links", status_code=201)
def client_review_link(req_id: str, body: ClientLinkIn, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        r = _load_req(cur, req_id)
        cur.execute("SELECT bp.profile_id, bp.status FROM blind_profiles bp JOIN applications a USING (application_id) "
                    "WHERE a.requisition_id=%s AND bp.profile_id = ANY(%s)", (req_id, body.profile_ids))
        rows = cur.fetchall()
        if len(rows) != len(set(body.profile_ids)):
            err(400, "ERR_PROFILE_SCOPE", "All profiles must belong to this requisition")
        blocked = [x["profile_id"] for x in rows if x["status"] != "READY"]
        if blocked:
            err(409, "ERR_RESIDUAL_PII", f"Fix residual PII before sharing: {blocked}")
        token, row = _new_link(cur, ctx, "client_review",
                               {"requisition_id": req_id, "profile_ids": body.profile_ids,
                                "client_pod_id": r["client_pod_id"]}, body.reviewer_label)
    telemetry.emit(ctx, "guest.link_created", {"purpose": "client_review", "link_id": row["link_id"],
                                               "profiles": len(body.profile_ids), "expires_hours": GUEST_LINK_HOURS,
                                               "hcm_seat_required": False}, ui_trigger="Guest-ReviewTokenModal.create")
    return {"link_id": row["link_id"], "token": token, "url": f"/guest/{token}", "expires_at": str(row["expires_at"])}


@app.get(API + "/requisitions/{req_id}/guest-links")
def list_guest_links(req_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        _load_req(cur, req_id)
        cur.execute("SELECT g.link_id, g.purpose, g.reviewer_label, g.expires_at, g.revoked_at, g.view_count, g.scope, "
                    "coalesce((SELECT json_agg(json_build_object('profile_id', r.profile_id, 'decision', r.decision, "
                    "'comment', r.comment, 'at', r.created_at)) FROM guest_reviews r WHERE r.link_id=g.link_id), '[]') "
                    "AS reviews FROM guest_links g WHERE g.scope->>'requisition_id'=%s ORDER BY g.created_at DESC",
                    (req_id,))
        return jsonable(cur.fetchall())


@app.post(API + "/guest-links/{link_id}/revoke")
def revoke_link(link_id: str, ctx: Ctx = Depends(get_ctx)):
    with tx(ctx) as cur:
        cur.execute("UPDATE guest_links SET revoked_at=now() WHERE link_id=%s AND revoked_at IS NULL RETURNING link_id",
                    (link_id,))
        if not cur.fetchone():
            err(404, "ERR_NOT_FOUND", "Link not found or already revoked")
        audit.write(cur, ctx, "guest_link", link_id, "REVOKED", {})
    telemetry.emit(ctx, "guest.link_revoked", {"link_id": link_id})
    return {"revoked": True}


# ------------------------------------------------------------------ guest side (no account, no HCM seat)
def _guest(token: str):
    with raw() as cur:
        cur.execute("SELECT * FROM lookup_guest_link(%s)", (_token_hash(token),))
        g = cur.fetchone()
    tc = {"tenant_id": g["tenant_id"] if g else None, "tenant_mode": g and g["tenant_mode"], "client_pod_id": None,
          "actor_hash": "guest", "actor_role": "guest"}
    if not g:
        telemetry.emit(None, "guest.link_denied", {"reason": "unknown_token", "http_status": 404}, tenant_override=tc)
        err(404, "ERR_LINK_INVALID", "This review link is not valid")
    now = datetime.now(timezone.utc)
    if g["revoked_at"] or g["expires_at"] < now:
        reason = "revoked" if g["revoked_at"] else "expired"
        telemetry.emit(None, "guest.link_denied", {"reason": reason, "http_status": 410, "link_id": g["link_id"]},
                       tenant_override=tc)
        err(410, "ERR_LINK_" + reason.upper(), f"This review link was {reason}. Ask your recruiter for a new one.")
    ctx = Ctx(tenant_id=g["tenant_id"], tenant_mode=g["tenant_mode"], actor_id=f"guest:{g['link_id']}",
              actor_role="guest_" + g["purpose"], client_pod_id=(g["scope"] or {}).get("client_pod_id"),
              exec_comp_authorized=False)
    return g, ctx, tc


@app.get(API + "/guest/{token}")
def guest_view(token: str):
    g, ctx, tc = _guest(token)
    scope = g["scope"]
    with tx(ctx) as cur:
        cur.execute("UPDATE guest_links SET view_count=view_count+1 WHERE link_id=%s", (g["link_id"],))
        audit.write(cur, ctx, "guest_link", g["link_id"], "VIEWED", {"requisition_id": scope.get("requisition_id")})
        brand = _settings(cur, ctx.tenant_id).get("guest_brand") or {"name": "Pragmati"}
        if g["purpose"] == "approval":
            cur.execute("SELECT t.task_id, t.node_key, t.approver_role, t.status, t.due_at, r.requisition_code, "
                        "r.job_title, r.jd_text, r.budget_check, r.hcm_position_ref, r.offer_salary_vnd, r.frozen_reason FROM approval_tasks t "
                        "JOIN requisitions r USING (requisition_id) WHERE t.task_id=%s", (scope["task_id"],))
            payload = {"task": cur.fetchone()}
        else:
            cur.execute("SELECT r.requisition_code, r.job_title FROM requisitions r WHERE requisition_id=%s",
                        (scope["requisition_id"],))
            req = cur.fetchone()
            cur.execute("SELECT profile_id, alias, content FROM blind_profiles WHERE profile_id = ANY(%s) "
                        "AND status='READY'", (scope["profile_ids"],))
            profs = cur.fetchall()
            cur.execute("SELECT profile_id, decision, comment FROM guest_reviews WHERE link_id=%s", (g["link_id"],))
            payload = {"requisition": req, "profiles": profs, "reviews": cur.fetchall()}
    telemetry.emit(None, "guest.link_opened", {"purpose": g["purpose"], "link_id": g["link_id"], "http_status": 200,
                                               "hcm_seat_required": False}, tenant_override=tc)
    return jsonable({"purpose": g["purpose"], "reviewer_label": g["reviewer_label"], "expires_at": g["expires_at"],
                     "brand": brand,
                     "notice": ("Read-only scoped review. No candidate data on this page. No account needed."
                                if g["purpose"] == "approval" else
                                "Read-only scoped review. Legal name, contacts, employers and compensation masked. "
                                "No account needed."), **payload})


class GuestDecision(BaseModel):
    decision: str
    comment: Optional[str] = None
    profile_id: Optional[str] = None


@app.post(API + "/guest/{token}/decision")
def guest_decide(token: str, body: GuestDecision):
    g, ctx, tc = _guest(token)
    if g["purpose"] == "approval":
        with tx(ctx) as cur:
            task, status, h, hrs, req_status, cycle = _decide(
                cur, ctx, g["scope"]["task_id"], Decision(decision=body.decision, comment=body.comment),
                "guest_link", f"guest:{g['link_id']}:{g['reviewer_label']}", "risk_committee")
        _emit_decision(None, task, status, "guest_link", hrs, req_status, cycle, tenant_override=tc)
        return {"status": status, "decision_hash": h, "requisition_status": req_status}
    if body.profile_id not in g["scope"]["profile_ids"]:
        err(403, "ERR_OUT_OF_SCOPE", "Profile is not part of this review link")
    if body.decision not in ("INTERESTED", "NOT_NOW"):
        err(400, "ERR_BAD_DECISION", "decision must be INTERESTED or NOT_NOW")
    with tx(ctx) as cur:
        cur.execute("INSERT INTO guest_reviews (tenant_id, link_id, profile_id, decision, comment) "
                    "VALUES (%s,%s,%s,%s,%s) RETURNING review_id", (ctx.tenant_id, g["link_id"], body.profile_id,
                                                                    body.decision, body.comment))
        rid = cur.fetchone()["review_id"]
        audit.write(cur, ctx, "guest_review", rid, body.decision,
                    {"requisition_id": g["scope"]["requisition_id"], "profile_id": body.profile_id})
    telemetry.emit(None, "guest.review_submitted", {"link_id": g["link_id"], "decision": body.decision,
                                                    "captured_in_ats": True}, tenant_override=tc)
    return {"review_id": rid}


# ================================================================== telemetry & metrics
class UiEvent(BaseModel):
    event_name: str
    ui_trigger: Optional[str] = None
    properties: dict = Field(default_factory=dict)


@app.post(API + "/telemetry/ui")
def ui_event(body: UiEvent, ctx: Ctx = Depends(get_ctx)):
    if not body.event_name.startswith("ui."):
        err(400, "ERR_EVENT", "UI may only emit ui.* events")
    try:
        return telemetry.emit(ctx, body.event_name, body.properties, ui_trigger=body.ui_trigger)
    except ValueError as e:
        err(400, "ERR_TELEMETRY_PII", str(e))


def _events(tenant_id: str, since_id: int, limit: int = 100):
    with raw() as cur:
        cur.execute("SELECT * FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s AND event_id > %s "
                    "ORDER BY event_id DESC LIMIT %s", (tenant_id, since_id, limit))
        return jsonable(list(reversed(cur.fetchall())))


@app.get(API + "/telemetry")
def telemetry_list(since_id: int = 0, ctx: Ctx = Depends(get_ctx)):
    return _events(ctx.tenant_id, since_id)


@app.get(API + "/telemetry/stream")
async def telemetry_stream(actor: str, since_id: int = 0):
    ctx = get_ctx(actor)

    async def gen():
        last = since_id
        for _ in range(3600):
            evs = await asyncio.to_thread(_events, ctx.tenant_id, last, 50)
            for e in evs:
                last = e["event_id"]
                yield f"data: {json.dumps(e)}\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get(API + "/metrics")
def metrics(ctx: Ctx = Depends(get_ctx)):
    """Leading indicators computed from telemetry (Artifact 12 impact traceability)."""
    t = ctx.tenant_id
    q = {
        "ack_ms_p95": "SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY (properties->>'ack_ms')::int) v "
                      "FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s AND event_name='screening.batch_acked'",
        "http_504_count": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                          "AND (properties->>'http_status')='504'",
        "cost_per_eval_usd": "SELECT round(avg((properties->>'cost_per_eval_usd')::numeric),4) v FROM telemetry_events "
                             "WHERE tenant_context->>'tenant_id'=%s AND event_name='screening.batch_completed'",
        "blended_cost_per_run_usd": "SELECT round(avg((properties->>'token_cost_usd')::numeric),4) v FROM telemetry_events "
                                    "WHERE tenant_context->>'tenant_id'=%s AND event_name='screening.batch_completed'",
        "collisions_blocked": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                              "AND event_name='pod.collision_blocked'",
        "post_approval_freezes": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                 "AND event_name='req.frozen'",
        "extraction_cache_hit_ratio": "SELECT round(avg(((properties->>'extraction_cache_hit')::boolean)::int),3) v "
                                      "FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                      "AND event_name='screening.cv_evaluated'",
        "partial_extraction_share": "SELECT round(avg(((properties->>'partial')::boolean)::int),3) v FROM telemetry_events "
                                    "WHERE tenant_context->>'tenant_id'=%s AND event_name='screening.cv_evaluated'",
        "override_count": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                          "AND event_name='screening.override_logged'",
        "approval_cycle_hours_avg": "SELECT round(avg((properties->>'cycle_hours')::numeric),2) v FROM telemetry_events "
                                    "WHERE tenant_context->>'tenant_id'=%s AND event_name='approval.quorum_reached'",
        "approvals_via_guest_link": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                    "AND event_name='approval.decided' AND properties->>'via'='guest_link'",
        "guest_link_403_count": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                "AND event_name LIKE 'guest.%%' AND (properties->>'http_status')='403'",
        "anon_seconds_per_cv_avg": "SELECT round(avg((properties->>'duration_sec')::numeric),3) v FROM telemetry_events "
                                   "WHERE tenant_context->>'tenant_id'=%s AND event_name='anon.profile_generated'",
        "anon_exports_blocked": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                "AND event_name='anon.export_blocked'",
        "standalone_req_422_count": "SELECT count(*) v FROM telemetry_events WHERE tenant_context->>'tenant_id'=%s "
                                    "AND event_name='req.created' AND (properties->>'http_status')='422'",
    }
    out = {}
    with raw() as cur:
        for k, sql in q.items():
            cur.execute(sql, (t,))
            v = cur.fetchone()["v"]
            out[k] = float(v) if v is not None else None
    return out


# ------------------------------------------------------------------ static frontend
STATIC = Path(os.getenv("STATIC_DIR", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
if STATIC.exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        return FileResponse(STATIC / "index.html")
