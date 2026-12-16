-- =============================================================================
-- Pragmati TalentFlow W3 prototype schema (v2)
-- Fixes vs. data room DDL (Doc 5.1):
--   ARCH-BN-01  requisitions no longer have NOT NULL FKs to hcm_positions/org_units.
--               HCM link is an optional external reference checked by a port adapter.
--   ARCH-BN-03  candidate_skill_chunks: tenant_id / client_pod_id / confidentiality_tier
--               promoted to indexed columns + FORCE ROW LEVEL SECURITY.
--   ARCH-BN-04  single reporting_manager_id replaced by approval policy DAG + tasks.
--   Audit       append-only, hash-chained audit_log (SBV 7-year bundle).
-- The app connects as role pragmati_app (NOT superuser) so RLS is enforced.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pragmati_app') THEN
    CREATE ROLE pragmati_app LOGIN PASSWORD 'pragmati_app' NOSUPERUSER NOBYPASSRLS;
  END IF;
END $$;

-- Session helpers: every request sets these with SET LOCAL inside its transaction.
CREATE OR REPLACE FUNCTION app_tenant() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT nullif(current_setting('app.current_tenant_id', true), '') $$;
CREATE OR REPLACE FUNCTION app_pod() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT nullif(current_setting('app.client_pod_id', true), '') $$;
CREATE OR REPLACE FUNCTION app_exec_ok() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT coalesce(nullif(current_setting('app.exec_comp_authorized', true), ''), 'false')::boolean $$;

-- ---------------------------------------------------------------- tenants & users
CREATE TABLE tenants (
  tenant_id   text PRIMARY KEY,
  name        text NOT NULL,
  tenant_mode text NOT NULL CHECK (tenant_mode IN ('hcm_coupled','standalone')),
  settings    jsonb NOT NULL DEFAULT '{}'    -- config, not code: cost_guard, guest_brand
);

CREATE TABLE users (
  user_id      text PRIMARY KEY,
  tenant_id    text NOT NULL REFERENCES tenants(tenant_id),
  display_name text NOT NULL,
  email        text NOT NULL,
  role         text NOT NULL,          -- recruiter, recops, branch_hiring_manager, risk_committee, hr_director, delivery_director
  client_pod_id text,
  has_paid_seat boolean NOT NULL DEFAULT true,
  exec_comp_authorized boolean NOT NULL DEFAULT false
);

-- ---------------------------------------------------------------- PeopleCore (HCM) side
-- Only hcm_coupled tenants have rows here. The ATS never FKs to these tables.
CREATE TABLE hcm_org_units (
  org_unit_id text PRIMARY KEY,
  tenant_id   text NOT NULL,
  org_name    text NOT NULL
);
CREATE TABLE hcm_positions (
  position_id text PRIMARY KEY,
  tenant_id   text NOT NULL,
  org_unit_id text NOT NULL REFERENCES hcm_org_units(org_unit_id),
  title       text NOT NULL,
  budget_ledger_id text NOT NULL,
  is_open     boolean NOT NULL DEFAULT true,
  confidentiality_tier text NOT NULL DEFAULT 'standard',
  budget_max_vnd bigint                     -- monthly gross ceiling for the position
);

-- ---------------------------------------------------------------- approval policies (DAG)
CREATE TABLE approval_policies (
  policy_id  text PRIMARY KEY,
  tenant_id  text NOT NULL REFERENCES tenants(tenant_id),
  name       text NOT NULL,
  dag        jsonb NOT NULL      -- {"nodes":[{"key","role","depends_on":[],"sla_hours"}], "quorum":"all"}
);

-- ---------------------------------------------------------------- requisitions (decoupled)
CREATE TABLE requisitions (
  requisition_id   text PRIMARY KEY DEFAULT ('REQ-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id        text NOT NULL REFERENCES tenants(tenant_id),
  requisition_code text NOT NULL,
  job_title        text NOT NULL,
  jd_text          text NOT NULL,
  required_skills  text[] NOT NULL DEFAULT '{}',
  min_years        numeric NOT NULL DEFAULT 0,
  client_pod_id    text,                 -- standalone pods (Silico)
  hcm_position_ref text,                 -- optional external ref, NO FK (checked by PositionBudgetPort)
  hcm_org_unit_ref text,
  budget_check     jsonb,                -- adapter result
  confidentiality_tier text NOT NULL DEFAULT 'standard',
  approval_policy_id text REFERENCES approval_policies(policy_id),
  offer_salary_vnd bigint,               -- part of what the approvers sign off (hcm_coupled tenants)
  status           text NOT NULL DEFAULT 'DRAFT',  -- DRAFT, PENDING_APPROVAL, FROZEN, OPEN, REJECTED
  frozen_reason    text,                 -- set when an approved requisition was edited (v14.xlsm parity)
  created_by       text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, requisition_code)
);

CREATE TABLE approval_tasks (
  task_id        text PRIMARY KEY DEFAULT ('APT-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  requisition_id text NOT NULL REFERENCES requisitions(requisition_id),
  node_key       text NOT NULL,
  approver_role  text NOT NULL,
  status         text NOT NULL DEFAULT 'PENDING',   -- WAITING (deps), PENDING, APPROVED, REJECTED
  depends_on     text[] NOT NULL DEFAULT '{}',
  due_at         timestamptz,
  decided_at     timestamptz,
  decided_by     text,
  decided_via    text,                              -- in_app | guest_link
  decision_comment text,
  escalated_at   timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- candidates & documents
CREATE TABLE candidates (
  candidate_id text PRIMARY KEY,
  tenant_id    text NOT NULL,
  client_pod_id text,
  full_name    text NOT NULL,
  email        text,
  phone        text,
  source_type  text NOT NULL DEFAULT 'external_direct'
               CHECK (source_type IN ('internal_bench','external_direct','external_agency')),
  bench_rolloff_date date,
  -- Multi-pod lock. Holds an opaque submittal id only: other pods learn THAT it is locked, never by whom.
  global_lock_status text NOT NULL DEFAULT 'AVAILABLE'
               CHECK (global_lock_status IN ('AVAILABLE','SOFT_LOCKED','HARD_LOCKED','PLACED')),
  lock_submittal_id text,
  lock_review_at    timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);

-- One shared candidate master, many pod submittals (clean data room v2.0, 5.1).
CREATE TABLE ats_pod_submittals (
  submittal_id   text PRIMARY KEY DEFAULT ('SUB-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  candidate_id   text NOT NULL REFERENCES candidates(candidate_id),
  requisition_id text NOT NULL,
  client_pod_id  text NOT NULL,
  submittal_status text NOT NULL CHECK (submittal_status IN
                 ('SUBMITTED','INTERVIEW_FINAL','OFFER_ACCEPTED','PLACED','WITHDRAWN')),
  withdrawn_reason text,
  created_by     text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (requisition_id, candidate_id)
);

-- Transactional outbox for HireEventPort (Silico Bench ERP today, VN-PaySync later).
CREATE TABLE outbox_events (
  event_id        text PRIMARY KEY DEFAULT ('EVT-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id       text NOT NULL,
  event_type      text NOT NULL,
  schema_version  text NOT NULL DEFAULT '1.0',
  idempotency_key text NOT NULL,
  payload         jsonb NOT NULL,
  status          text NOT NULL DEFAULT 'PENDING',  -- PENDING, HELD, DELIVERED
  attempts        int NOT NULL DEFAULT 0,
  last_result     text,
  latency_ms      int,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE documents (
  doc_id       text PRIMARY KEY DEFAULT ('DOC-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id    text NOT NULL,
  candidate_id text NOT NULL REFERENCES candidates(candidate_id),
  filename     text NOT NULL,
  sha256       text NOT NULL,
  content      bytea NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE applications (
  application_id text PRIMARY KEY DEFAULT ('APP-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  requisition_id text NOT NULL REFERENCES requisitions(requisition_id),
  candidate_id   text NOT NULL REFERENCES candidates(candidate_id),
  doc_id         text REFERENCES documents(doc_id),
  client_pod_id  text,
  -- Status is per (candidate x requisition): PASS for job A can be REJECT for job B.
  status         text NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW','PASS','HOLD','REJECT')),
  status_source  text,                  -- AI_SUGGESTION_ACCEPTED | RECRUITER_OVERRIDE | RECRUITER
  status_reason  text,
  status_by      text,
  status_at      timestamptz,
  latest_eval_id text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (requisition_id, candidate_id)
);

-- ---------------------------------------------------------------- screening (F4)
CREATE TABLE screening_runs (
  run_id         text PRIMARY KEY DEFAULT ('RUN-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  requisition_id text NOT NULL REFERENCES requisitions(requisition_id),
  jd_hash        text NOT NULL,
  total          int NOT NULL,
  done           int NOT NULL DEFAULT 0,
  failed         int NOT NULL DEFAULT 0,
  extraction_cache_hits int NOT NULL DEFAULT 0,
  score_cache_hits int NOT NULL DEFAULT 0,
  cost_usd       numeric(10,4) NOT NULL DEFAULT 0,
  fallback_used  boolean NOT NULL DEFAULT false,
  status         text NOT NULL DEFAULT 'QUEUED',   -- QUEUED, RUNNING, DONE
  ack_ms         int,
  created_by     text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  finished_at    timestamptz
);

CREATE TABLE evaluations (
  eval_id        text PRIMARY KEY DEFAULT ('EV-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  run_id         text NOT NULL REFERENCES screening_runs(run_id),
  application_id text NOT NULL REFERENCES applications(application_id),
  score          numeric(5,4),
  band           text,          -- A, B, C, D
  ai_suggestion  text,          -- PASS, HOLD, MANUAL_REVIEW (never REJECT)
  legacy_score_4096 numeric(5,4),
  pages_total    int,
  pages_parsed   int,
  chars_parsed   int,
  partial_extraction boolean NOT NULL DEFAULT false,
  ocr_pages      int NOT NULL DEFAULT 0,        -- pages recovered by OCR (no text layer)
  years_exp      numeric,
  citations      jsonb NOT NULL DEFAULT '[]',   -- [{skill, page, offset, snippet}]
  missing        jsonb NOT NULL DEFAULT '[]',
  injection_flag boolean NOT NULL DEFAULT false,
  pii_redacted_count int NOT NULL DEFAULT 0,
  extraction_cache_hit boolean NOT NULL DEFAULT false,
  score_cache_hit boolean NOT NULL DEFAULT false,
  cost_usd       numeric(10,4) NOT NULL DEFAULT 0,
  model          text,
  fallback       boolean NOT NULL DEFAULT false,
  latency_ms     int,
  error          text,
  created_at     timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- vector pool (RLS)
CREATE TABLE candidate_skill_chunks (
  chunk_id        text PRIMARY KEY,
  tenant_id       text NOT NULL,
  client_pod_id   text,
  confidentiality_tier text NOT NULL DEFAULT 'standard',
  exclusivity_lock boolean NOT NULL DEFAULT false,
  candidate_id    text,
  chunk_text      text NOT NULL,
  embedding       vector(64) NOT NULL
);
CREATE INDEX idx_chunks_tenant ON candidate_skill_chunks (tenant_id, client_pod_id, confidentiality_tier);

-- ---------------------------------------------------------------- guest links (shared primitive)
CREATE TABLE guest_links (
  link_id     text PRIMARY KEY DEFAULT ('GL-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id   text NOT NULL,
  purpose     text NOT NULL CHECK (purpose IN ('approval','client_review')),
  scope       jsonb NOT NULL,       -- {"task_id"} or {"requisition_id","profile_ids":[...],"client_pod_id"}
  reviewer_label text NOT NULL,     -- e.g. "Risk Committee", "US Fintech client lead" (no email stored)
  token_hash  text NOT NULL UNIQUE,
  expires_at  timestamptz NOT NULL,
  revoked_at  timestamptz,
  created_by  text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  view_count  int NOT NULL DEFAULT 0
);

CREATE TABLE guest_reviews (
  review_id   text PRIMARY KEY DEFAULT ('GR-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id   text NOT NULL,
  link_id     text NOT NULL REFERENCES guest_links(link_id),
  profile_id  text NOT NULL,
  decision    text NOT NULL CHECK (decision IN ('INTERESTED','NOT_NOW')),
  comment     text,
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- blind profiles (F5)
CREATE TABLE blind_profiles (
  profile_id     text PRIMARY KEY DEFAULT ('BP-' || substr(gen_random_uuid()::text,1,8)),
  tenant_id      text NOT NULL,
  application_id text NOT NULL REFERENCES applications(application_id),
  alias          text NOT NULL,
  content        jsonb NOT NULL,
  residual_findings jsonb NOT NULL DEFAULT '[]',
  status         text NOT NULL,      -- READY, BLOCKED_RESIDUAL_PII
  created_by     text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- audit log (append-only, hash chain)
CREATE TABLE audit_log (
  seq        bigserial PRIMARY KEY,
  tenant_id  text NOT NULL,
  entity_type text NOT NULL,
  entity_id  text NOT NULL,
  action     text NOT NULL,
  actor_id   text NOT NULL,
  actor_role text NOT NULL,
  payload    jsonb NOT NULL DEFAULT '{}',
  prev_hash  text NOT NULL,
  hash       text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;
CREATE TRIGGER trg_audit_no_update BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();

-- ---------------------------------------------------------------- telemetry (PII-free)
CREATE TABLE telemetry_events (
  event_id   bigserial PRIMARY KEY,
  ts         timestamptz NOT NULL DEFAULT now(),
  event_name text NOT NULL,
  ui_trigger text,
  tenant_context jsonb NOT NULL,
  properties jsonb NOT NULL DEFAULT '{}'
);

-- ---------------------------------------------------------------- RLS
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['users','approval_policies','approval_tasks','candidates','documents',
    'screening_runs','evaluations','outbox_events','guest_links','guest_reviews','blind_profiles','audit_log']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())', t);
  END LOOP;
END $$;

-- Applications and pod submittals: tenant + pod ring-fence.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['applications','ats_pod_submittals']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY pod_isolation ON %I USING (tenant_id = app_tenant() AND (app_pod() IS NULL '
                   'OR client_pod_id IS NULL OR client_pod_id = app_pod())) WITH CHECK (tenant_id = app_tenant())', t);
  END LOOP;
END $$;

-- Requisitions: tenant + pod + exec tier gate (exec_band_L9 needs hr_exec_comp_authorized).
ALTER TABLE requisitions ENABLE ROW LEVEL SECURITY;
ALTER TABLE requisitions FORCE ROW LEVEL SECURITY;
CREATE POLICY req_isolation ON requisitions
  USING (tenant_id = app_tenant() AND (confidentiality_tier <> 'exec_band_L9' OR app_exec_ok())
         AND (app_pod() IS NULL OR client_pod_id IS NULL OR client_pod_id = app_pod()))
  WITH CHECK (tenant_id = app_tenant());

-- Vector chunks: tenant + exec tier + pod ring-fence, applied BEFORE cosine scan.
ALTER TABLE candidate_skill_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE candidate_skill_chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY chunk_isolation ON candidate_skill_chunks
  USING (
    tenant_id = app_tenant()
    AND (confidentiality_tier <> 'exec_band_L9' OR app_exec_ok())
    AND (app_pod() IS NULL OR client_pod_id IS NULL OR client_pod_id = app_pod() OR exclusivity_lock = false)
  )
  WITH CHECK (tenant_id = app_tenant());

-- HCM tables are read through the PeopleCore adapter with tenant filter.
ALTER TABLE hcm_positions ENABLE ROW LEVEL SECURITY;
ALTER TABLE hcm_positions FORCE ROW LEVEL SECURITY;
CREATE POLICY hcm_pos_isolation ON hcm_positions USING (tenant_id = app_tenant());

-- Narrow SECURITY DEFINER lookups used before a tenant context exists.
CREATE OR REPLACE FUNCTION lookup_actor(p_user_id text)
RETURNS TABLE(user_id text, tenant_id text, tenant_mode text, display_name text, role text,
              client_pod_id text, has_paid_seat boolean, exec_comp_authorized boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
  SELECT u.user_id, u.tenant_id, t.tenant_mode, u.display_name, u.role, u.client_pod_id,
         u.has_paid_seat, u.exec_comp_authorized
  FROM users u JOIN tenants t USING (tenant_id) WHERE u.user_id = p_user_id $$;

CREATE OR REPLACE FUNCTION list_actors()
RETURNS TABLE(user_id text, tenant_id text, tenant_mode text, display_name text, role text,
              client_pod_id text, has_paid_seat boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
  SELECT u.user_id, u.tenant_id, t.tenant_mode, u.display_name, u.role, u.client_pod_id, u.has_paid_seat
  FROM users u JOIN tenants t USING (tenant_id) ORDER BY u.tenant_id, u.user_id $$;

CREATE OR REPLACE FUNCTION lookup_guest_link(p_token_hash text)
RETURNS TABLE(link_id text, tenant_id text, tenant_mode text, purpose text, scope jsonb,
              reviewer_label text, expires_at timestamptz, revoked_at timestamptz)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
  SELECT g.link_id, g.tenant_id, t.tenant_mode, g.purpose, g.scope, g.reviewer_label, g.expires_at, g.revoked_at
  FROM guest_links g JOIN tenants t USING (tenant_id) WHERE g.token_hash = p_token_hash $$;

GRANT USAGE ON SCHEMA public TO pragmati_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO pragmati_app;
REVOKE UPDATE, DELETE ON audit_log FROM pragmati_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pragmati_app;
-- tenants + telemetry are not tenant-scoped rows (telemetry carries tenant_context json, no PII)
