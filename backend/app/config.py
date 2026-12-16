import os

# App connects as a NON-superuser role so PostgreSQL RLS is enforced.
APP_DSN = os.getenv("APP_DSN", "postgresql://pragmati_app:pragmati_app@localhost:5432/pragmati")
# Owner DSN is only used by migrate/seed scripts.
OWNER_DSN = os.getenv("OWNER_DSN", "postgresql://pragmati:pragmati@localhost:5432/pragmati")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# ---- FinOps price list. Unit prices come from clean data room v2.0, 5.3; the adapter itself is a mock,
#      so every $ the prototype shows is (real call counts) x (these prices), not an invoice.
COST_EXTRACTION_PER_CV = float(os.getenv("COST_EXTRACTION_PER_CV", "0.0005"))  # parse + scrub + embed, per new CV
COST_LOCAL_RERANK_BATCH = float(os.getenv("COST_LOCAL_RERANK_BATCH", "0.01"))  # local reranker, per batch with new CVs
COST_RERANK_PER_CV = float(os.getenv("COST_RERANK_PER_CV", "0.018"))           # frontier LLM rubric, top-K only
RERANK_TOP_K = int(os.getenv("RERANK_TOP_K", "15"))
COST_GUARD_THRESHOLD = float(os.getenv("COST_GUARD_THRESHOLD", "0.25"))        # design system 5.2, level 2
OFFER_OVER_BUDGET_LIMIT = 0.15                                                 # block offers >15% above budget
LOCK_REVIEW_HOURS = 48
SIM_LLM_LATENCY_MS = int(os.getenv("SIM_LLM_LATENCY_MS", "250"))                # per fresh extraction
LLM_TIMEOUT_MS = 2500                                                            # GOV-AI-SAFE 5.5 s1

# Circuit breaker (GOV-AI-SAFE 5.5 s5)
CB_ERROR_RATE = 0.05
CB_WINDOW_SEC = 60
CB_MIN_CALLS = 5

# Cache TTL (30 days per spec)
CACHE_TTL_SEC = 30 * 24 * 3600

GUEST_LINK_HOURS = 72
APPROVAL_SLA_HOURS = 48

BENCH_ERP_HMAC_SECRET = os.getenv("BENCH_ERP_HMAC_SECRET", "demo-only-secret")

QUEUE_KEY = "pragmati:screening:jobs"
