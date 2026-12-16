"""SI-F5: 1-click blind CV, residual-PII gate, 72h scoped guest link, revoke/expiry, telemetry PII-free."""
import json
import re

import psycopg

from app import telemetry
from app.config import OWNER_DSN
from conftest import as_, drain

LINH = "u_linh"


def _pass_two(client):
    client.post("/api/v2/requisitions/REQ-SI-311/screening-runs", headers=as_(LINH))
    drain()
    rows = client.get("/api/v2/requisitions/REQ-SI-311/applications?limit=50", headers=as_(LINH)).json()
    picks = [r for r in rows if r["band"] == "A" and not r["partial_extraction"]][:2]
    for p in picks:
        client.post(f"/api/v2/applications/{p['application_id']}/status", headers=as_(LINH), json={"status": "PASS"})
    return picks


def test_blind_profile_removes_pii_and_employers(client):
    picks = _pass_two(client)
    with psycopg.connect(OWNER_DSN) as c:
        cand = c.execute("SELECT full_name, email, phone FROM candidates WHERE candidate_id=%s",
                         (picks[0]["candidate_id"],)).fetchone()
    r = client.post(f"/api/v2/applications/{picks[0]['application_id']}/blind-profile", headers=as_(LINH))
    assert r.status_code == 201
    b = r.json()
    assert b["status"] == "READY" and b["residual_findings"] == []
    blob = json.dumps(b["content"], ensure_ascii=False)
    for secret in cand:
        assert secret not in blob
    assert not re.search(r"(Tiki|VNG|MoMo|FPT|Grab|Shopee|Zalopay|KMS|NashTech|Axon|One Mount|Be Group)", blob)
    assert b["content"]["masking_report"]["total"] >= 4
    assert b["duration_sec"] < 5                                   # vs 20-40 min/CV manual Word redaction


def test_manual_edit_with_pii_blocks_sharing(client):
    rows = client.get("/api/v2/requisitions/REQ-SI-311/blind-profiles", headers=as_(LINH)).json()
    pid = rows[0]["profile_id"]
    r = client.patch(f"/api/v2/blind-profiles/{pid}", headers=as_(LINH),
                     json={"summary": "Great fit. Call him on 0903 123 456 or nam [at] gmail dot com"})
    assert r.json()["status"] == "BLOCKED_RESIDUAL_PII"
    assert {f["kind"] for f in r.json()["residual_findings"]} >= {"EMAIL_OBFUSCATED"}
    r = client.post("/api/v2/requisitions/REQ-SI-311/client-review-links", headers=as_(LINH),
                    json={"profile_ids": [pid]})
    assert r.status_code == 409 and r.json()["error_code"] == "ERR_RESIDUAL_PII"
    r = client.patch(f"/api/v2/blind-profiles/{pid}", headers=as_(LINH),
                     json={"summary": "Senior Go platform lead, strong on distributed systems and Kubernetes."})
    assert r.json()["status"] == "READY"


def test_client_link_scoped_review_revoke_and_expiry(client):
    picks = client.get("/api/v2/requisitions/REQ-SI-311/applications?limit=50", headers=as_(LINH)).json()
    second = [p for p in picks if p["status"] == "PASS"][1]
    pid2 = client.post(f"/api/v2/applications/{second['application_id']}/blind-profile", headers=as_(LINH)).json()["profile_id"]
    pids = [p["profile_id"] for p in client.get("/api/v2/requisitions/REQ-SI-311/blind-profiles",
                                               headers=as_(LINH)).json() if p["status"] == "READY"]
    link = client.post("/api/v2/requisitions/REQ-SI-311/client-review-links", headers=as_(LINH),
                       json={"profile_ids": [pids[0]], "reviewer_label": "EU Insurtech engineering lead"}).json()
    g = client.get(f"/api/v2/guest/{link['token']}")
    assert g.status_code == 200
    assert [p["profile_id"] for p in g.json()["profiles"]] == [pids[0]]     # only what was shared
    # out-of-scope profile
    r = client.post(f"/api/v2/guest/{link['token']}/decision", json={"profile_id": pid2, "decision": "INTERESTED"})
    assert r.status_code == 403
    r = client.post(f"/api/v2/guest/{link['token']}/decision",
                    json={"profile_id": pids[0], "decision": "INTERESTED", "comment": "Book a tech interview"})
    assert r.status_code == 200
    links = client.get("/api/v2/requisitions/REQ-SI-311/guest-links", headers=as_(LINH)).json()
    assert links[0]["reviews"][0]["decision"] == "INTERESTED"            # feedback captured in ATS, not Slack
    client.post(f"/api/v2/guest-links/{link['link_id']}/revoke", headers=as_(LINH))
    assert client.get(f"/api/v2/guest/{link['token']}").status_code == 410
    # expiry
    link2 = client.post("/api/v2/requisitions/REQ-SI-311/client-review-links", headers=as_(LINH),
                        json={"profile_ids": [pids[0]]}).json()
    with psycopg.connect(OWNER_DSN) as c:
        c.execute("UPDATE guest_links SET expires_at = now() - interval '1 minute' WHERE link_id=%s", (link2["link_id"],))
    r = client.get(f"/api/v2/guest/{link2['token']}")
    assert r.status_code == 410 and r.json()["error_code"] == "ERR_LINK_EXPIRED"
    assert client.get("/api/v2/guest/not-a-token").status_code == 404


def test_other_pod_cannot_see_requisition(client):
    assert client.get("/api/v2/requisitions/REQ-SI-311/blind-profiles", headers=as_("u_quan")).status_code == 404
    assert client.get("/api/v2/requisitions/REQ-SI-311", headers=as_("u_quan")).status_code == 404
    reqs = [r["requisition_id"] for r in client.get("/api/v2/requisitions", headers=as_("u_quan")).json()]
    assert "REQ-SI-311" not in reqs


def test_telemetry_rejects_pii():
    for bad in ({"email": "a@b.com"}, {"note": "call 0903123456"}, {"x": "CCCD 079203001234"}):
        try:
            telemetry.validate("ui.view_opened", bad)
            raise AssertionError("should reject")
        except ValueError:
            pass


def test_no_pii_in_any_stored_event_and_required_events_exist(client):
    from app.core.pii import contains_pii_value
    with psycopg.connect(OWNER_DSN) as c:
        rows = c.execute("SELECT event_name, tenant_context, properties FROM telemetry_events").fetchall()
        names = {r[0] for r in rows}
        with_names = c.execute("SELECT full_name, email FROM candidates").fetchall()
    for _, tc, props in rows:
        assert not contains_pii_value(props)
    dump = json.dumps([r[1:] for r in rows], ensure_ascii=False)
    for full_name, email in with_names[:30]:
        assert full_name not in dump and (not email or email not in dump)
    for ev in ("screening.batch_acked", "screening.cv_evaluated", "screening.batch_completed",
               "screening.override_logged", "approval.decided", "approval.quorum_reached", "approval.escalated",
               "anon.profile_generated", "anon.export_blocked", "guest.link_created", "guest.link_opened",
               "guest.review_submitted", "guest.link_denied", "pool.search_executed", "req.created"):
        assert ev in names, ev
