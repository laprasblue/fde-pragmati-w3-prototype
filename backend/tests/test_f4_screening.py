"""F4 shared core: async ingest, full-doc scoring, cache, HITL, override, RLS, circuit breaker."""
from pathlib import Path

from app.config import COST_EXTRACTION_PER_CV
from app.ports import llm
from conftest import as_, drain

CVS = Path(__file__).resolve().parents[1] / "seed" / "cvs" / "REQ-SI-311"
LINH, QUAN, KHANH, BRANCH, THAO = "u_linh", "u_quan", "u_khanh", "u_branch01", "u_thao"


def _apps(client, user, req):
    rows, off = [], 0
    while True:
        page = client.get(f"/api/v2/requisitions/{req}/applications?offset={off}&limit=50", headers=as_(user)).json()
        rows += page
        if len(page) < 50:
            return rows
        off += 50


def test_upload_45_cvs_returns_202_fast_and_never_504(client):
    # new standalone req so this batch is a real upload (not the seeded one)
    r = client.post("/api/v2/requisitions", headers=as_(LINH), json={
        "requisition_code": "REQ-SIL-2026-400", "job_title": "Lead Golang Distributed Systems Engineer",
        "jd_text": "Go platform lead", "required_skills": ["Go", "Kubernetes", "PostgreSQL", "gRPC",
                                                           "Distributed systems", "AWS"], "min_years": 8})
    assert r.status_code == 201
    req = r.json()["requisition_id"]
    files = [("files", (p.name, p.read_bytes(), "application/pdf")) for p in sorted(CVS.glob("*.pdf"))]
    assert len(files) == 45
    r = client.post(f"/api/v2/requisitions/{req}/cvs", headers=as_(LINH), files=files)
    assert r.status_code == 202
    body = r.json()
    assert body["queued"] == 44 and body["duplicates_merged"] == 1 and body["ack_ms"] < 250, body
    assert drain() == 44
    run = client.get(f"/api/v2/screening-runs/{body['run_id']}", headers=as_(LINH)).json()
    assert run["status"] == "DONE" and run["done"] == 43 and run["failed"] == 1   # 1 corrupt file
    rows = _apps(client, LINH, req)
    assert len(rows) == 44
    corrupt = [x for x in rows if x["error"]]
    assert len(corrupt) == 1 and corrupt[0]["band"] == "D" and corrupt[0]["ai_suggestion"] == "MANUAL_REVIEW"


def test_full_document_fixes_senior_underscoring(client):
    client.post("/api/v2/requisitions/REQ-SI-311/screening-runs", headers=as_(LINH))
    drain()
    rows = _apps(client, LINH, "REQ-SI-311")
    seniors = [x for x in rows if x["pages_total"] and x["pages_total"] >= 3 and not x["partial_extraction"]]
    assert seniors
    for s in seniors:
        assert float(s["legacy_score_4096"]) < 0.45      # what MAX_CHARS=4096 produced
        assert s["band"] == "A"                            # full document
        assert s["pages_parsed"] == s["pages_total"]


def test_no_autonomous_rejection(client):
    rows = _apps(client, LINH, "REQ-SI-311")
    assert all(x["ai_suggestion"] in ("PASS", "HOLD", "MANUAL_REVIEW") for x in rows)
    assert all(x["status"] == "NEW" for x in rows)       # AI never moves status by itself


def test_edge_cases_partial_and_injection(client):
    rows = _apps(client, LINH, "REQ-SI-311")
    partial = [x for x in rows if x["partial_extraction"]]
    assert len(partial) == 1 and partial[0]["ai_suggestion"] == "MANUAL_REVIEW"
    inj = [x for x in rows if x["injection_flag"]]
    assert len(inj) == 1
    detail = client.get(f"/api/v2/applications/{inj[0]['application_id']}", headers=as_(LINH)).json()
    assert detail["evaluation"]["score"] is not None     # instruction text ignored, scored on evidence


def test_cache_jd_punctuation_edit_costs_zero(client):
    client.patch("/api/v2/requisitions/REQ-SI-311", headers=as_(LINH),
                 json={"job_title": "Lead Golang, Distributed-Systems Engineer!!"})
    rid = client.post("/api/v2/requisitions/REQ-SI-311/screening-runs", headers=as_(LINH)).json()["run_id"]
    drain()
    run = client.get(f"/api/v2/screening-runs/{rid}", headers=as_(LINH)).json()
    assert run["extraction_cache_hits"] == 44 and run["score_cache_hits"] == 44   # 44 readable CVs
    assert float(run["cost_usd"]) == 0.0


def test_skill_change_reuses_extraction(client):
    client.patch("/api/v2/requisitions/REQ-SI-311", headers=as_(LINH),
                 json={"required_skills": ["Go", "Kubernetes", "PostgreSQL", "Kafka"]})
    rid = client.post("/api/v2/requisitions/REQ-SI-311/screening-runs", headers=as_(LINH)).json()["run_id"]
    drain()
    run = client.get(f"/api/v2/screening-runs/{rid}", headers=as_(LINH)).json()
    assert run["extraction_cache_hits"] == 44
    assert float(run["cost_usd"]) == 0.0               # re-sorted on cached skill profiles, no model call


def test_cost_per_eval_under_budget(client):
    m = client.get("/api/v2/metrics", headers=as_(LINH)).json()
    assert m["cost_per_eval_usd"] is not None and m["cost_per_eval_usd"] <= 0.08
    assert m["http_504_count"] == 0
    assert m["ack_ms_p95"] < 250


def test_recruiter_override_needs_reason_and_is_audited(client):
    rows = _apps(client, LINH, "REQ-SI-311")
    low = next(x for x in rows if x["band"] == "D" and not x["error"])
    url = f"/api/v2/applications/{low['application_id']}/status"
    r = client.post(url, headers=as_(LINH), json={"status": "PASS", "reason": "short"})
    assert r.status_code == 400 and r.json()["error_code"] == "ERR_OVERRIDE_REASON"
    r = client.post(url, headers=as_(LINH), json={"status": "PASS",
                                                    "reason": "Read pages 2-4 manually: 6 yrs Go at a fintech, strong"})
    assert r.status_code == 200 and r.json()["override"] is True
    hist = client.get(f"/api/v2/applications/{low['application_id']}", headers=as_(LINH)).json()["history"]
    assert hist[-1]["action"] == "STATUS_PASS" and hist[-1]["payload"]["override"] is True
    assert hist[-1]["actor_id"] == LINH


def test_reject_needs_reason_code(client):
    rows = _apps(client, LINH, "REQ-SI-311")
    x = next(r for r in rows if r["band"] in ("C", "D") and not r["error"] and r["status"] == "NEW")
    url = f"/api/v2/applications/{x['application_id']}/status"
    assert client.post(url, headers=as_(LINH), json={"status": "REJECT"}).status_code == 400
    assert client.post(url, headers=as_(LINH), json={"status": "REJECT", "reason_code": "SKILL_GAP"}).status_code == 200


def test_status_is_per_requisition(client):
    """Same candidate can be PASS for job A and REJECT for job B (instructor's pod question)."""
    a = _apps(client, LINH, "REQ-SI-311")
    b = _apps(client, LINH, [r for r in client.get("/api/v2/requisitions", headers=as_(LINH)).json()
                             if r["requisition_code"] == "REQ-SIL-2026-400"][0]["requisition_id"])
    common = {x["candidate_id"] for x in a} & {x["candidate_id"] for x in b}
    assert common    # same CV pack applied to two reqs -> two independent application rows


def test_rls_exec_band_never_reaches_branch_manager(client):
    r = client.post("/api/v2/pool/search", headers=as_(BRANCH), json={"query": "Treasury ALM Basel III salary"})
    ids = [c["chunk_id"] for c in r.json()["chunks"]]
    assert "CHK-CB-EXEC-99" not in ids and ids
    r = client.post("/api/v2/pool/search", headers=as_(THAO), json={"query": "Treasury ALM Basel III salary"})
    assert "CHK-CB-EXEC-99" in [c["chunk_id"] for c in r.json()["chunks"]]
    assert client.get("/api/v2/requisitions/REQ-CB-094", headers=as_(BRANCH)).status_code == 404
    assert client.get("/api/v2/requisitions/REQ-CB-094", headers=as_(THAO)).status_code == 200


def test_rls_pod_ring_fence(client):
    r = client.post("/api/v2/pool/search", headers=as_(LINH), json={"query": "Go gRPC payments architect Kafka"})
    ids = [c["chunk_id"] for c in r.json()["chunks"]]
    assert "CHK-SIL-POD-A1" not in ids          # exclusive to US pod
    assert "CHK-SIL-BENCH-07" in ids            # other pod but not locked -> visible (bench redeploy)
    r = client.post("/api/v2/pool/search", headers=as_(QUAN), json={"query": "Go gRPC payments architect"})
    assert "CHK-SIL-POD-A1" in [c["chunk_id"] for c in r.json()["chunks"]]


def test_cross_tenant_isolation(client):
    assert client.get("/api/v2/requisitions/REQ-CB-089", headers=as_(LINH)).status_code == 404
    ids = [c["chunk_id"] for c in client.post("/api/v2/pool/search", headers=as_(LINH),
                                              json={"query": "operational risk RCSA"}).json()["chunks"]]
    assert not any(i.startswith("CHK-CB") for i in ids)


def test_circuit_breaker_falls_back_without_errors(client):
    llm.r().flushdb()  # cold cache so the model is actually called
    client.post("/api/v2/admin/simulate-llm-outage", headers=as_(KHANH), json={"on": True})
    rid = client.post("/api/v2/requisitions/REQ-CB-089/screening-runs?confirm_spend=true",
                      headers=as_(KHANH)).json()["run_id"]
    drain()
    run = client.get(f"/api/v2/screening-runs/{rid}", headers=as_(KHANH)).json()
    assert run["status"] == "DONE" and run["fallback_used"] is True
    assert run["done"] + run["failed"] == run["total"]
    assert llm.CircuitBreaker("ten_carbon_bank").is_open()
    client.post("/api/v2/admin/simulate-llm-outage", headers=as_(KHANH), json={"on": False})
    assert not llm.CircuitBreaker("ten_carbon_bank").is_open()


def test_extraction_cost_constant_is_sane():
    assert COST_EXTRACTION_PER_CV < 0.08
