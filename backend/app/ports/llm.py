"""ModelPort + mock adapter + circuit breaker.

Tiering: deterministic parse + embedding for every new CV, local reranker per batch, frontier LLM on top-K only.
The mock keeps the same contract, cost and latency profile so FinOps telemetry is meaningful.
Outage can be simulated per tenant (Redis key) to demo the deterministic fallback.
"""
import json
import random
import time
from typing import Dict, List, Optional

import redis

from ..config import (CB_ERROR_RATE, CB_MIN_CALLS, CB_WINDOW_SEC, COST_EXTRACTION_PER_CV, COST_RERANK_PER_CV,
                      LLM_TIMEOUT_MS, REDIS_URL, SIM_LLM_LATENCY_MS)
from ..core import screening as sc

_r: Optional[redis.Redis] = None


def r() -> redis.Redis:
    global _r
    if _r is None:
        _r = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=30, health_check_interval=15)
    return _r


class ModelError(Exception):
    pass


class CircuitBreaker:
    """OPEN when error rate > 5% over 60s (min 5 calls). Half-open after window passes."""

    def __init__(self, tenant_id: str):
        self.k_calls = f"cb:{tenant_id}:calls"
        self.k_errs = f"cb:{tenant_id}:errs"
        self.k_open = f"cb:{tenant_id}:open"

    def is_open(self) -> bool:
        return bool(r().exists(self.k_open))

    def record(self, ok: bool) -> bool:
        p = r().pipeline()
        p.incr(self.k_calls); p.expire(self.k_calls, CB_WINDOW_SEC)
        if not ok:
            p.incr(self.k_errs); p.expire(self.k_errs, CB_WINDOW_SEC)
        p.execute()
        calls = int(r().get(self.k_calls) or 0)
        errs = int(r().get(self.k_errs) or 0)
        if calls >= CB_MIN_CALLS and errs / calls > CB_ERROR_RATE:
            r().set(self.k_open, "1", ex=CB_WINDOW_SEC)
            return True
        return False

    def reset(self):
        r().delete(self.k_calls, self.k_errs, self.k_open)


def outage_key(tenant_id: str) -> str:
    return f"sim:llm_outage:{tenant_id}"


class MockModelAdapter:
    name_extract = "tier1-parse-embed (mock)"
    name_rerank = "frontier-rerank-v1 (mock)"

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id

    def extract_profile(self, redacted_pages: List[str]) -> Dict:
        """Structured extraction over the FULL document. Raises ModelError on simulated outage."""
        if r().exists(outage_key(self.tenant_id)):
            time.sleep(min(LLM_TIMEOUT_MS, 50) / 1000)
            raise ModelError("simulated provider 503")
        jitter = random.uniform(0.6, 1.4)
        time.sleep(SIM_LLM_LATENCY_MS * jitter / 1000)
        skills = sc.find_skills(redacted_pages)
        years = sc.find_years("\n".join(redacted_pages))
        return {"skills_found": skills, "years_exp": years, "cost_usd": COST_EXTRACTION_PER_CV,
                "model": self.name_extract}

    def rerank_cost(self, n: int) -> float:
        return round(n * COST_RERANK_PER_CV, 4)


def fallback_profile(pages: List[str]) -> Dict:
    """Deterministic BM25-style keyword scorer (no model call, $0). Badge: DETERMINISTIC_FALLBACK_ACTIVE."""
    return {"skills_found": sc.find_skills(pages), "years_exp": sc.find_years("\n".join(pages)),
            "cost_usd": 0.0, "model": "deterministic-keyword-fallback"}


# ---------------- caches (Redis, 30-day TTL)
def cache_get(key: str) -> Optional[Dict]:
    v = r().get(key)
    return json.loads(v) if v else None


def cache_set(key: str, value: Dict, ttl: int):
    r().set(key, json.dumps(value), ex=ttl)
