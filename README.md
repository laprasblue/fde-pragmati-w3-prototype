# Pragmati TalentFlow – Week 3 prototype (Artifact 10 + 12)

A working full-stack prototype for three flows from the Session 6 handout:

| Flow | Client | What the prototype does |
|---|---|---|
| **F4 CV screening** (shared core) | Carbon Bank + Silico | Upload up to 150 CVs, HTTP 202 in < 250 ms, a Redis queue and workers, full-document parsing (no 4,096-char cut), SHA-256 cache, 4-band HITL, recruiter override with reason, RLS on the vector pool, circuit breaker with fallback |
| **CB-F1 dual-matrix approval** | Carbon Bank | Requisition is not tied to HCM by FK. Branch Manager and Risk Committee approve in parallel with a 48h SLA and escalation. Risk Committee needs no HR seat (guest link). Hash-chained audit log |
| **SI-F5 blind CV + client review** | Silico | 1-click blind CV, strict PII re-scan that blocks sharing, 72h scoped guest link for the client, feedback stored in the ATS, revoke and expiry |

The stack follows data room Doc 5.1: **Python FastAPI, React 18 + TypeScript, PostgreSQL 15 + pgvector, Redis 7**, so there is no new ADR. The LLM and embedding APIs are mocks that use the same contract (see `docs/ASSUMPTIONS.md`).

## Run

```bash
docker compose up --build        # then open http://localhost:8080
```

Without Docker, see `scripts/dev.sh` (needs PostgreSQL with pgvector, Redis, Python 3.11+, Node 20+).

Use the **Signed in as** menu to switch users (mock SSO):

| User | Tenant | Use it for |
|---|---|---|
| Linh (recruiter, EU Insurtech pod) | Silico | F4 screening, SI-F5 blind CV and client link |
| Quan (recruiter, US Payments pod) | Silico | Pod ring-fence check (sees the US-locked candidate) |
| Khanh Bui (RecOps) | Carbon Bank | Create a requisition, send the Risk Committee link, F4 |
| Branch Director D1 | Carbon Bank | In-app approval; cannot see `exec_band_L9` |
| Risk Committee Chair | Carbon Bank | Has no seat, so in-app approval is refused (403) and they use the guest link |
| Thao Vu (HR Director) | Carbon Bank | Exec-authorised, so she sees the confidential VP Treasury req |

A guided demo script is in `docs/DEMO_SCRIPT.md`.

## Tests

```bash
cd backend && pytest -q          # 28 tests, needs the db + redis from docker compose
```

The tests cover every flow and the edge cases: 45-CV upload, corrupt PDF, scanned page, prompt injection in a CV, duplicate CV, cache on JD edit, override rules, no auto-reject, RLS (tenant / exec band / pod), parallel quorum, guest approval, SLA escalation, append-only audit, residual-PII block, link scope, revoke, expiry, LLM outage fallback, and no PII in telemetry.

## Layout

```
backend/app/main.py            API (all flows)
backend/app/worker.py          screening worker (Redis queue)
backend/app/schema.sql         schema v2 + RLS policies
backend/app/core/              screening, PII redaction, embeddings
backend/app/ports/             PositionBudgetPort (PeopleCore / Standalone), ModelPort (mock LLM + breaker)
backend/app/anonymize.py       blind CV builder + verifier
backend/app/telemetry.py       PII-free event emitter
backend/seed/                  seed data + CV PDF generator (75 CVs in seed/cvs)
frontend/src/                  React workbench + guest page + telemetry console
docs/                          assumptions, test data, telemetry schema, demo script
```
