"""CB-F1: decoupled requisition + parallel dual-matrix approval + guest link for non-seat Risk Committee."""
import psycopg
import pytest

from app import audit
from app.config import APP_DSN
from conftest import as_

KHANH, BRANCH, RISK, LINH = "u_khanh", "u_branch01", "u_risk", "u_linh"


def test_standalone_requisition_needs_no_hcm(client):
    r = client.post("/api/v2/requisitions", headers=as_(LINH), json={
        "requisition_code": "REQ-SIL-2026-500", "job_title": "Senior Go Engineer", "jd_text": "Go",
        "required_skills": ["Go"], "min_years": 5})
    assert r.status_code == 201, r.text       # was HTTP 422 ERR_FK_HCM_POSITION_NULL
    assert r.json()["budget_check"]["adapter"] == "StandaloneAdapter"
    assert r.json()["status"] == "OPEN"


def test_hcm_tenant_must_reference_open_position(client):
    base = {"requisition_code": "REQ-CB-X", "job_title": "Teller", "jd_text": "x"}
    r = client.post("/api/v2/requisitions", headers=as_(KHANH), json=base)
    assert r.status_code == 422 and r.json()["error_code"] == "ERR_POSITION_REQUIRED"
    r = client.post("/api/v2/requisitions", headers=as_(KHANH), json={**base, "position_ref": "POS-CB-4430"})
    assert r.status_code == 422 and r.json()["error_code"] == "ERR_POSITION_NOT_BUDGETED"


def _create_cb(client, code):
    r = client.post("/api/v2/requisitions", headers=as_(KHANH), json={
        "requisition_code": code, "job_title": "Branch Credit Officer", "jd_text": "Credit appraisal",
        "required_skills": ["Credit appraisal", "AML/KYC"], "min_years": 3, "position_ref": "POS-CB-4420"})
    assert r.status_code == 201
    return r.json()["requisition_id"]


def test_parallel_dual_approval_with_guest_risk_committee(client):
    req = _create_cb(client, "REQ-CB-2026-201")
    d = client.get(f"/api/v2/requisitions/{req}", headers=as_(KHANH)).json()
    tasks = {t["node_key"]: t for t in d["approval_tasks"]}
    assert {t["status"] for t in tasks.values()} == {"PENDING"}         # both in parallel, not linear
    assert all(t["due_at"] for t in tasks.values())                      # 48h SLA timers

    # Risk Committee has no workbench seat -> in-app is refused, guest link works
    r = client.post(f"/api/v2/approvals/{tasks['risk_committee']['task_id']}/decide", headers=as_(RISK),
                    json={"decision": "APPROVE"})
    assert r.status_code == 403 and r.json()["error_code"] == "ERR_USE_GUEST_LINK"
    link = client.post(f"/api/v2/approvals/{tasks['risk_committee']['task_id']}/guest-link", headers=as_(KHANH),
                       json={"reviewer_label": "Operational Risk Committee"}).json()

    # branch manager approves in app -> still waiting for quorum
    r = client.post(f"/api/v2/approvals/{tasks['branch_manager']['task_id']}/decide", headers=as_(BRANCH),
                    json={"decision": "APPROVE"})
    assert r.status_code == 200 and r.json()["requisition_status"] is None

    g = client.get(f"/api/v2/guest/{link['token']}")                       # no X-Actor-Id, no seat
    assert g.status_code == 200 and g.json()["purpose"] == "approval"
    r = client.post(f"/api/v2/guest/{link['token']}/decision", json={"decision": "APPROVE"})
    assert r.status_code == 200 and r.json()["requisition_status"] == "OPEN"

    bundle = client.get(f"/api/v2/requisitions/{req}/audit-bundle", headers=as_(KHANH)).json()
    assert bundle["chain_verification"]["valid"] is True
    actions = [e["action"] for e in bundle["entries"]]
    assert actions.count("APPROVED") == 2 and "QUORUM_OPEN" in actions
    vias = {e["payload"].get("via") for e in bundle["entries"] if e["action"] == "APPROVED"}
    assert vias == {"in_app", "guest_link"}


def test_wrong_role_cannot_approve(client):
    req = _create_cb(client, "REQ-CB-2026-202")
    t = client.get(f"/api/v2/requisitions/{req}", headers=as_(KHANH)).json()["approval_tasks"][0]
    r = client.post(f"/api/v2/approvals/{t['task_id']}/decide", headers=as_(KHANH), json={"decision": "APPROVE"})
    assert r.status_code == 403


def test_rejection_needs_reason_and_closes_req(client):
    req = _create_cb(client, "REQ-CB-2026-203")
    t = [x for x in client.get(f"/api/v2/requisitions/{req}", headers=as_(KHANH)).json()["approval_tasks"]
         if x["node_key"] == "branch_manager"][0]
    url = f"/api/v2/approvals/{t['task_id']}/decide"
    assert client.post(url, headers=as_(BRANCH), json={"decision": "REJECT", "comment": "no"}).status_code == 400
    r = client.post(url, headers=as_(BRANCH), json={"decision": "REJECT",
                                                   "comment": "Headcount moved to Q1 per branch budget review"})
    assert r.json()["requisition_status"] == "REJECTED"
    # cannot screen a req that is not approved
    assert client.post(f"/api/v2/requisitions/{req}/screening-runs", headers=as_(KHANH)).status_code == 409


def test_sla_escalation(client):
    r = client.post("/api/v2/admin/sla-tick", headers=as_(KHANH), json={"simulate_hours_ahead": 0})
    assert r.json()["escalated"] >= 1          # REQ-CB-101 risk step is past 48h in seed data
    d = client.get("/api/v2/requisitions/REQ-CB-101", headers=as_(KHANH)).json()
    assert any(t["escalated_at"] for t in d["approval_tasks"])


def test_audit_log_is_append_only_and_tamper_evident(client):
    with psycopg.connect(APP_DSN) as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT set_config('app.current_tenant_id','ten_carbon_bank',false)")
            conn.execute("UPDATE audit_log SET actor_id='someone_else'")
    rows = client.get("/api/v2/requisitions/REQ-CB-089/audit-bundle", headers=as_(KHANH)).json()["entries"]
    assert rows
    # recompute on a tampered copy -> chain breaks
    from app.db import Ctx, tx
    with tx(Ctx("ten_carbon_bank", "hcm_coupled", "t", "t")) as cur:
        cur.execute("SELECT * FROM audit_log ORDER BY seq")
        chain = cur.fetchall()
    assert audit.verify_chain(chain)["valid"] is True
    chain[1]["payload"] = {"tampered": True}
    assert audit.verify_chain(chain)["valid"] is False
