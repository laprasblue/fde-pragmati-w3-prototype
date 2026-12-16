"""Reset schema and load realistic test data.  Run: python -m seed.seed  (from backend/)

Data is based on the Pragmati data room (tenants, stakeholders, requisitions, leaked chunks)
plus generated CV PDFs. Everything is fictional.
"""
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import audit                       # noqa: E402
from app.config import OWNER_DSN            # noqa: E402
from app.core.embedding import embed        # noqa: E402
from app.core.pii import fold              # noqa: E402
from app.db import Ctx                      # noqa: E402
from seed.cv_factory import build_pdf, corrupt_file, scanned_cv  # noqa: E402

CV_OUT = ROOT / "seed" / "cvs"

# What differs per client is data here, not a code branch.
TENANTS = [("ten_carbon_bank", "Carbon Bank Vietnam", "hcm_coupled",
            json.dumps({"cost_guard": "confirm", "guest_brand": {"name": "Carbon Bank"}})),
           ("ten_silico_vn", "Silico Offshore Engineering Hub", "standalone",
            json.dumps({"cost_guard": "silent", "guest_brand": {"name": "Silico"}}))]

USERS = [
    # user_id, tenant, name, email, role, pod, paid_seat, exec_ok
    ("u_khanh", "ten_carbon_bank", "Khanh Bui (RecOps, SH-6)", "khanh.bui@carbonbank.vn", "recops", None, True, False),
    ("u_branch01", "ten_carbon_bank", "Branch Director D1", "branch.mgr01@carbonbank.vn", "branch_hiring_manager", None, True, False),
    ("u_risk", "ten_carbon_bank", "Risk Committee Chair (no HR seat)", "risk.committee.chair@carbonbank.vn", "risk_committee", None, False, False),
    ("u_thao", "ten_carbon_bank", "Thao Vu (HR Director, SH-5)", "thao.vu@carbonbank.vn", "hr_director", None, True, True),
    ("u_linh", "ten_silico_vn", "Linh (Recruiter, EU Insurtech pod)", "linh@silico.vn", "recruiter", "pod_eu_insurtech", True, False),
    ("u_quan", "ten_silico_vn", "Quan (Recruiter, US Payments pod)", "quan@silico.vn", "recruiter", "pod_us_stripe_clone", True, False),
    ("u_mai", "ten_silico_vn", "Mai Truong (Delivery Director, SH-8)", "mai.truong@silico.vn", "delivery_director", None, True, False),
]

CB_DAG = {"name": "Carbon Bank dual-matrix v1", "quorum": "all",
          "nodes": [{"key": "branch_manager", "role": "branch_hiring_manager", "depends_on": [], "sla_hours": 48},
                    {"key": "risk_committee", "role": "risk_committee", "depends_on": [], "sla_hours": 48}]}

CB_SKILLS = ["Operational risk", "Basel III", "SBV Circular 09", "KRI/KPI", "RCSA", "Internal audit"]
SI_SKILLS = ["Go", "Kubernetes", "PostgreSQL", "gRPC", "Distributed systems", "AWS"]


def _ascii(person) -> str:
    """ASCII file names survive zip tools and git on every OS; the worker restores the accents from the CV heading."""
    return fold(person["full_name"]).replace(" ", "_")


def mix(n_total, rng):
    """Archetype mix per batch (shows every band + edge cases)."""
    kinds = (["senior_multipage"] * 9 + ["strong_short"] * 6 + ["partial_fit"] * 10 + ["weak"] * 8 +
             ["scanned_page"] * 1 + ["injection"] * 1)
    while len(kinds) < n_total - 2:
        kinds.append(rng.choice(["partial_fit", "weak", "senior_multipage", "strong_short"]))
    rng.shuffle(kinds)
    return kinds[: n_total - 2]


def main():
    rng = random.Random(614)
    with psycopg.connect(OWNER_DSN, row_factory=dict_row, autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO public;")
        cur.execute((ROOT / "app" / "schema.sql").read_text())
        cur.executemany("INSERT INTO tenants VALUES (%s,%s,%s,%s)", TENANTS)
        cur.executemany("INSERT INTO users VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", USERS)

        # PeopleCore (Carbon Bank only)
        cur.executemany("INSERT INTO hcm_org_units VALUES (%s,%s,%s)", [
            ("ORG-CB-BR01", "ten_carbon_bank", "Carbon Bank Saigon Tower Branch"),
            ("ORG-CB-RISK", "ten_carbon_bank", "Operational Risk Division"),
            ("ORG-CB-EXEC", "ten_carbon_bank", "Executive Board & Treasury")])
        cur.executemany("INSERT INTO hcm_positions VALUES (%s,%s,%s,%s,%s,%s,%s)", [
            ("POS-CB-4410", "ten_carbon_bank", "ORG-CB-RISK", "Senior Operational Risk Officer", "GL-CB-2026-RISK-09", True, "standard"),
            ("POS-CB-4420", "ten_carbon_bank", "ORG-CB-BR01", "Branch Credit Officer", "GL-CB-2026-RETAIL-11", True, "standard"),
            ("POS-CB-4430", "ten_carbon_bank", "ORG-CB-BR01", "Teller (frozen)", "GL-CB-2026-RETAIL-12", False, "standard"),
            ("POS-CB-9901", "ten_carbon_bank", "ORG-CB-EXEC", "VP Treasury & ALM (Confidential)", "GL-CB-2026-EXEC-L9", True, "exec_band_L9")])
        cur.executemany("UPDATE hcm_positions SET budget_max_vnd=%s WHERE position_id=%s", [
            (60_000_000, "POS-CB-4410"), (30_000_000, "POS-CB-4420"), (12_000_000, "POS-CB-4430"),
            (420_000_000, "POS-CB-9901")])
        cur.execute("INSERT INTO approval_policies VALUES (%s,%s,%s,%s)",
                    ("POL-CB-MATRIX-V1", "ten_carbon_bank", CB_DAG["name"], json.dumps(CB_DAG)))

        cb = Ctx("ten_carbon_bank", "hcm_coupled", "u_khanh", "recops", None, True)
        si = Ctx("ten_silico_vn", "standalone", "u_linh", "recruiter", "pod_eu_insurtech")

        reqs = [
            # id, tenant, code, title, skills, min_years, pod, pos, org, tier, status, created_ago_h
            ("REQ-CB-089", "ten_carbon_bank", "REQ-CB-2026-089", "Senior Operational Risk Officer", CB_SKILLS, 5, None,
             "POS-CB-4410", "ORG-CB-RISK", "standard", "OPEN", 30),
            ("REQ-CB-094", "ten_carbon_bank", "REQ-CB-2026-094", "VP Treasury & ALM Replacement (Confidential)",
             ["Treasury", "ALM", "Basel III"], 12, None, "POS-CB-9901", "ORG-CB-EXEC", "exec_band_L9", "OPEN", 200),
            ("REQ-CB-101", "ten_carbon_bank", "REQ-CB-2026-101", "Branch Credit Officer (District 1)",
             ["Credit appraisal", "AML/KYC", "SQL"], 3, None, "POS-CB-4420", "ORG-CB-BR01", "standard",
             "PENDING_APPROVAL", 50),
            ("REQ-SI-311", "ten_silico_vn", "REQ-SIL-2026-311", "Lead Golang Distributed Systems Engineer", SI_SKILLS,
             8, "pod_eu_insurtech", None, None, "standard", "OPEN", 2),
            ("REQ-SI-315", "ten_silico_vn", "REQ-SIL-2026-315", "Senior Rust Payments Engineer",
             ["Rust", "PostgreSQL", "Kafka"], 6, "pod_us_stripe_clone", None, None, "standard", "OPEN", 5),
            # same talent pool, rival client pod: proves the blind multi-pod lock
            ("REQ-SI-318", "ten_silico_vn", "REQ-SIL-2026-318", "Senior Go Platform Engineer (Payments)",
             ["Go", "Kubernetes", "PostgreSQL"], 5, "pod_us_stripe_clone", None, None, "standard", "OPEN", 1),
        ]
        for (rid, ten, code, title, skills, miny, pod, pos, org, tier, status, ago) in reqs:
            check = ({"adapter": "PeopleCoreAdapter", "position_ref": pos, "org_unit_ref": org, "ok": True}
                     if pos else {"adapter": "StandaloneAdapter", "ok": True})
            cur.execute("INSERT INTO requisitions (requisition_id, tenant_id, requisition_code, job_title, jd_text, "
                        "required_skills, min_years, client_pod_id, hcm_position_ref, hcm_org_unit_ref, budget_check, "
                        "confidentiality_tier, approval_policy_id, status, created_by, created_at) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now() - make_interval(hours => %s))",
                        (rid, ten, code, title, f"{title}. Must have: {', '.join(skills)}. {miny}+ years.",
                         skills, miny, pod, pos, org, json.dumps(check), tier,
                         "POL-CB-MATRIX-V1" if ten == "ten_carbon_bank" else None, status,
                         "u_khanh" if ten == "ten_carbon_bank" else "u_linh", ago))
            ctx = cb if ten == "ten_carbon_bank" else si
            audit.write(cur, ctx, "requisition", rid, "CREATED", {"code": code, "seed": True})
            if ten == "ten_carbon_bank":
                for node in CB_DAG["nodes"]:
                    done = status == "OPEN"
                    overdue = rid == "REQ-CB-101" and node["key"] == "risk_committee"
                    approved_branch = rid == "REQ-CB-101" and node["key"] == "branch_manager"
                    st = "APPROVED" if (done or approved_branch) else "PENDING"
                    cur.execute("INSERT INTO approval_tasks (tenant_id, requisition_id, node_key, approver_role, status, "
                                "due_at, decided_at, decided_by, decided_via, created_at) VALUES "
                                "(%s,%s,%s,%s,%s, now() - make_interval(hours => %s) + interval '48 hours', %s, %s, %s, "
                                "now() - make_interval(hours => %s)) RETURNING task_id",
                                (ten, rid, node["key"], node["role"], st, ago,
                                 None if st == "PENDING" else "now", None if st == "PENDING" else
                                 ("u_branch01" if node["key"] == "branch_manager" else "guest:seed:Risk Committee"),
                                 None if st == "PENDING" else ("in_app" if node["key"] == "branch_manager" else "guest_link"),
                                 ago))
                    tid = cur.fetchone()["task_id"]
                    if st == "APPROVED":
                        audit.write(cur, cb, "approval_task", tid, "APPROVED",
                                    {"requisition_id": rid, "node": node["key"], "seed": True},
                                    actor_id="u_branch01" if node["key"] == "branch_manager" else "guest:Risk Committee",
                                    actor_role=node["role"])
        cur.execute("UPDATE requisitions SET offer_salary_vnd=52000000 WHERE requisition_id='REQ-CB-089'")
        cur.execute("UPDATE requisitions SET offer_salary_vnd=28000000 WHERE requisition_id='REQ-CB-101'")
        cur.execute("UPDATE approval_tasks SET decided_at = created_at + interval '20 hours' WHERE decided_at IS NOT NULL")

        # ---- CVs
        CV_OUT.mkdir(parents=True, exist_ok=True)
        batches = [("REQ-CB-089", "ten_carbon_bank", None, "bank", 30), ("REQ-SI-311", "ten_silico_vn",
                                                                          "pod_eu_insurtech", "tech", 45)]
        for rid, ten, pod, domain, n in batches:
            out_dir = CV_OUT / rid
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir(parents=True)
            kinds = mix(n, rng)
            files = []
            for i, k in enumerate(kinds):
                person, data = build_pdf(rng, domain, k)
                files.append((person, data, f"{i + 1:02d}_{_ascii(person)}.pdf", k))
            # duplicate (same bytes, re-submitted from a second job board) and a corrupt scanner export
            dup = files[0]
            files.append((dup[0], dup[1], f"{n - 1:02d}_{_ascii(dup[0])}_ITviec_copy.pdf", "duplicate"))
            if domain == "bank":
                sp, sdata = scanned_cv(random.Random(9))
                files.append((sp, sdata, f"{n + 1:02d}_{_ascii(sp)}_scan.pdf", "scanned_cv"))
            cp, cdata = corrupt_file()
            files.append((cp, cdata, f"{n:02d}_Scan_0012.pdf", "corrupt"))
            manifest = []
            for person, data, fn, k in files:
                (out_dir / fn).write_bytes(data)
                digest = hashlib.sha256(data).hexdigest()
                cand = "CAND-" + hashlib.sha256((ten + digest).encode()).hexdigest()[:10] + ("-dup" if k == "duplicate" else "")
                cur.execute("INSERT INTO candidates (candidate_id, tenant_id, client_pod_id, full_name, email, phone) "
                            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            (cand, ten, pod, person["full_name"], person.get("email"), person.get("phone")))
                cur.execute("INSERT INTO documents (tenant_id, candidate_id, filename, sha256, content) "
                            "VALUES (%s,%s,%s,%s,%s) RETURNING doc_id", (ten, cand, fn, digest, data))
                doc = cur.fetchone()["doc_id"]
                cur.execute("INSERT INTO applications (tenant_id, requisition_id, candidate_id, doc_id, client_pod_id) "
                            "VALUES (%s,%s,%s,%s,%s)", (ten, rid, cand, doc, pod))
                manifest.append({"file": fn, "archetype": k})
            (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))

        # ---- two bench engineers rolling off, and five engineers both pods are pitching
        cur.execute("SELECT a.candidate_id, a.doc_id FROM applications a JOIN documents d USING (doc_id) "
                    "WHERE a.requisition_id='REQ-SI-311' AND d.filename NOT LIKE '%%copy%%' AND d.filename NOT LIKE '%%Scan%%' "
                    "ORDER BY length(d.content) DESC, d.filename LIMIT 5")
        shared = cur.fetchall()
        for i, x in enumerate(shared):
            cur.execute("INSERT INTO applications (tenant_id, requisition_id, candidate_id, doc_id, client_pod_id) "
                        "VALUES ('ten_silico_vn','REQ-SI-318',%s,%s,'pod_us_stripe_clone')", (x["candidate_id"], x["doc_id"]))
            if i < 2:
                cur.execute("UPDATE candidates SET source_type='internal_bench', bench_rolloff_date=current_date + %s "
                            "WHERE candidate_id=%s", (14 + 7 * i, x["candidate_id"]))

        # ---- talent pool chunks (incl. the two leak cases from the data room seed)
        chunks = [
            ("CHK-CB-EXEC-99", "ten_carbon_bank", None, "exec_band_L9", False,
             "CONFIDENTIAL succession benchmark [exec_band_L9]: incumbent VP Treasury base VND 420,000,000/mo + 35% "
             "SBV deferred risk bonus. Replacement ceiling approved by Comp Committee. Treasury ALM Basel III."),
            ("CHK-CB-RISK-01", "ten_carbon_bank", None, "standard", False,
             "Operational risk specialist, RCSA and KRI dashboards, SBV Circular 09 reporting, Basel III."),
            ("CHK-CB-RISK-02", "ten_carbon_bank", None, "standard", False,
             "Internal audit officer moving into operational risk; branch control testing; AML KYC."),
            ("CHK-SIL-POD-A1", "ten_silico_vn", "pod_us_stripe_clone", "standard", True,
             "RING-FENCED: Principal Rust/Payments architect, Go and gRPC, locked to pod_us_stripe_clone under NDA 4.2."),
            ("CHK-SIL-EU-01", "ten_silico_vn", "pod_eu_insurtech", "standard", False,
             "Senior Go engineer, Kubernetes, PostgreSQL, gRPC, distributed systems on AWS, insurtech claims."),
            ("CHK-SIL-BENCH-07", "ten_silico_vn", "pod_us_stripe_clone", "standard", False,
             "Bench roll-off 14 days: Go and Kafka engineer, distributed systems, AWS, available to any pod."),
        ]
        for cid, ten, pod, tier, lock, text in chunks:
            cur.execute("INSERT INTO candidate_skill_chunks VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                        (cid, ten, pod, tier, lock, None, text, embed(text)))
    print("seed ok:", CV_OUT)


if __name__ == "__main__":
    main()
