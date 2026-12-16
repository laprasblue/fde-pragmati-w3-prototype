"""Cost estimate shown before a batch runs (shared core). Same price list the worker bills with."""
from typing import Dict, List

from ..config import COST_EXTRACTION_PER_CV, COST_GUARD_THRESHOLD, COST_LOCAL_RERANK_BATCH, COST_RERANK_PER_CV, RERANK_TOP_K


def batch_cost(fresh: int, top_k: int) -> float:
    """Cold CVs: parse/embed each, one local rerank, frontier LLM on the top K only. Cached CVs cost nothing."""
    if fresh <= 0:
        return 0.0
    return round(fresh * COST_EXTRACTION_PER_CV + COST_LOCAL_RERANK_BATCH + top_k * COST_RERANK_PER_CV, 4)


def estimate(r, tenant_id: str, digests: List[str]) -> Dict:
    uniq = list(dict.fromkeys(digests))
    fresh = [d for d in uniq if not r.exists(f"ex:{tenant_id}:{d}") and not r.exists(f"bad:{tenant_id}:{d}")]
    cost = batch_cost(len(fresh), min(len(fresh), RERANK_TOP_K))
    return {"total": len(uniq), "cached": len(uniq) - len(fresh), "fresh": len(fresh),
            "estimated_cost_usd": cost, "threshold_usd": COST_GUARD_THRESHOLD,
            "over_threshold": cost > COST_GUARD_THRESHOLD}
