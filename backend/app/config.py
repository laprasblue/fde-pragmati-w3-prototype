import os

# App connects as a NON-superuser role so PostgreSQL RLS is enforced.
APP_DSN = os.getenv("APP_DSN", "postgresql://pragmati_app:pragmati_app@localhost:5432/pragmati")
# Owner DSN is only used by migrate/seed scripts.
OWNER_DSN = os.getenv("OWNER_DSN", "postgresql://pragmati:pragmati@localhost:5432/pragmati")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# ---- Simulated LLM economics (mock adapter). Values are assumptions, see docs/ASSUMPTIONS.md
COST_EXTRACTION_PER_CV = float(os.getenv("COST_EXTRACTION_PER_CV", "0.012"))   # compact model, full-doc
COST_RERANK_PER_CV = float(os.getenv("COST_RERANK_PER_CV", "0.040"))           # frontier rerank, top-K only
RERANK_TOP_K = int(os.getenv("RERANK_TOP_K", "20"))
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

QUEUE_KEY = "pragmati:screening:jobs"
