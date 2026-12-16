"""Shared-core ratio, counted from this repo (clean data room v2.0 asks for 60-75%, by capability, not by lines of code).

Rule: an item is "shared" only if BOTH clients run the same code path today. Something built to be reusable but used
by one client so far counts for that client. API routes and DB tables are read from the code, so a new one that
nobody classified fails the script.

Run from the repo root:  python scripts/shared_core.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
S, CB, SI = "shared", "Carbon Bank", "Silico"

MODULES = {"core/screening": S, "core/pii": S, "core/embedding": S, "core/finops": S, "audit": S, "telemetry": S,
           "worker": S, "db": S, "ports/llm": S, "ports/position_budget:PeopleCoreAdapter": CB,
           "ports/position_budget:StandaloneAdapter": SI, "ports/bench_erp": SI, "anonymize": SI}
WORKFLOWS = {"Create requisition through a budget port": S, "Ingest, read and score a CV batch": S,
             "Recruiter decision with override reason": S, "Zero-seat guest review link": S, "Talent pool search": S,
             "Cost estimate and guard": S, "AI outage fallback": S, "Audit bundle": S,
             "Parallel dual approval with 48h SLA": CB, "Freeze after a post-approval edit": CB,
             "Blind CV and client review": SI, "Multi-pod lock": SI, "Placement event to the ERP": SI}
UI = {"Shell and requisition rail": S, "Requisition form": S, "Screening batch panel": S, "Candidate table": S,
      "CV-INGEST-BADGE": S, "AI-EvidenceCard": S, "Talent pool search": S, "Guest page shell": S, "Audit trail": S,
      "Telemetry console": S, "Spend confirmation modal": CB, "Matrix-ApprovalGraph": CB, "Offer salary terms": CB,
      "Blind CV workspace": SI, "Pod submittal control": SI}
ROUTE_OWNER = [(r"/hcm/|/approvals/|/admin/sla-tick", CB),
               (r"blind-profile|client-review-links|/submittal|outbox-dispatch", SI)]
TABLE_OWNER = {"hcm_org_units": CB, "hcm_positions": CB, "approval_policies": CB, "approval_tasks": CB,
               "ats_pod_submittals": SI, "outbox_events": SI, "guest_reviews": SI, "blind_profiles": SI}
SHARED_ROUTES = r"/(actors|session|requisitions|screening-runs|applications|documents|pool|guest|guest-links|telemetry|metrics|admin/simulate-llm-outage)\b"
SHARED_TABLES = {"tenants", "users", "requisitions", "candidates", "documents", "applications", "screening_runs",
                 "evaluations", "candidate_skill_chunks", "guest_links", "audit_log", "telemetry_events"}


def routes():
    out = {}
    for verb, path in re.findall(r'@app\.(get|post|patch)\(API \+ "([^"]+)"', (ROOT / "backend/app/main.py").read_text()):
        owner = next((o for rx, o in ROUTE_OWNER if re.search(rx, path)), None)
        if owner is None and not re.match(SHARED_ROUTES, path):
            sys.exit(f"unclassified route: {verb} {path}")
        out[f"{verb.upper()} {path}"] = owner or S
    return out


def tables():
    names = re.findall(r"CREATE TABLE (\w+)", (ROOT / "backend/app/schema.sql").read_text())
    bad = [n for n in names if n not in TABLE_OWNER and n not in SHARED_TABLES]
    if bad:
        sys.exit(f"unclassified tables: {bad}")
    return {n: TABLE_OWNER.get(n, S) for n in names}


def main():
    layers = {"Backend modules": MODULES, "Workflows": WORKFLOWS, "API routes": routes(), "Data tables": tables(),
              "UI components": UI}
    print(f"{'Layer':<18}{'Shared':>8}{'Carbon':>8}{'Silico':>8}{'Total':>7}{'Ratio':>8}")
    tot, ratios = [0, 0, 0], []
    for name, items in layers.items():
        c = [sum(v == k for v in items.values()) for k in (S, CB, SI)]
        tot = [a + b for a, b in zip(tot, c)]
        ratios.append(c[0] / sum(c))
        print(f"{name:<18}{c[0]:>8}{c[1]:>8}{c[2]:>8}{sum(c):>7}{ratios[-1]:>8.0%}")
    print(f"{'All items':<18}{tot[0]:>8}{tot[1]:>8}{tot[2]:>8}{sum(tot):>7}{tot[0] / sum(tot):>8.0%}")
    print(f"Average of the five layers: {sum(ratios) / len(ratios):.0%}")


if __name__ == "__main__":
    main()
