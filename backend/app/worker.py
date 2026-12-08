"""Screening worker: consumes per-CV jobs from Redis (pragmati-redis-broker).

Run: python -m app.worker   (scale horizontally: N processes = N parallel CVs)
The HTTP thread only validates and enqueues (HTTP 202); all model calls happen here.
"""
import json

import redis
import time
from typing import Dict

from . import telemetry
from .config import CACHE_TTL_SEC, COST_RERANK_PER_CV, QUEUE_KEY, RERANK_TOP_K
from .core import pii
from .core import screening as sc
from .db import Ctx, tx
from .ports import llm


def system_ctx(tenant_id: str, tenant_mode: str) -> Ctx:
    return Ctx(tenant_id=tenant_id, tenant_mode=tenant_mode, actor_id="system:screening-worker",
               actor_role="system", exec_comp_authorized=True)


def _profile_from_pdf(content: bytes, candidate_name: str, tenant_id: str):
    """Full-doc extraction -> sanitize -> pre-LLM redaction -> model (or fallback)."""
    ex = sc.extract_pages(content)
    pages, injected = sc.sanitize(ex.page_texts)
    redacted, n_pii = [], 0
    for p in pages:
        t, f = pii.redact(p, [candidate_name])
        redacted.append(t)
        n_pii += len(f)
    breaker = llm.CircuitBreaker(tenant_id)
    fallback, tripped = False, False
    if breaker.is_open():
        out = llm.fallback_profile(redacted)
        fallback = True
    else:
        try:
            out = llm.MockModelAdapter(tenant_id).extract_profile(redacted)
            breaker.record(True)
        except llm.ModelError:
            tripped = breaker.record(False)
            out = llm.fallback_profile(redacted)
            fallback = True
    legacy_text = "\n".join(pages)[:sc.LEGACY_MAX_CHARS]
    profile = {
        "skills_found": out["skills_found"], "years_exp": out["years_exp"], "model": out["model"],
        "pages_total": ex.pages_total, "pages_parsed": ex.pages_parsed, "chars": ex.chars,
        "partial": ex.partial, "injection_flag": injected, "pii_redacted_count": n_pii,
        "legacy_skills": sc.find_skills([legacy_text]), "legacy_years": sc.find_years(legacy_text),
    }
    return profile, out["cost_usd"], fallback, tripped


def process_item(msg: Dict) -> None:
    t0 = time.perf_counter()
    ctx = system_ctx(msg["tenant_id"], msg["tenant_mode"])
    with tx(ctx) as cur:
        cur.execute(
            "SELECT a.application_id, a.candidate_id, c.full_name, d.content, d.sha256, "
            "r.requisition_id, r.job_title, r.required_skills, r.min_years, s.jd_hash "
            "FROM applications a JOIN candidates c USING (candidate_id) JOIN documents d ON d.doc_id=a.doc_id "
            "JOIN requisitions r ON r.requisition_id=a.requisition_id JOIN screening_runs s ON s.run_id=%s "
            "WHERE a.application_id=%s", (msg["run_id"], msg["application_id"]))
        row = cur.fetchone()
    if not row:  # application not visible / deleted: count as failed so the run still completes
        with tx(ctx) as cur:
            cur.execute("UPDATE screening_runs SET failed = failed + 1 WHERE run_id=%s RETURNING done, failed, total",
                        (msg["run_id"],))
            prog = cur.fetchone()
        if prog and prog["done"] + prog["failed"] >= prog["total"]:
            finalize_run(ctx, msg["run_id"])
        return
    content = bytes(row["content"])
    ex_key = f"ex:{ctx.tenant_id}:{row['sha256']}"          # tenant-scoped: no cross-tenant cache bleed
    sc_key = f"sc:{ctx.tenant_id}:{row['jd_hash']}:{row['sha256']}"
    cost, fallback, tripped, error = 0.0, False, False, None
    profile = llm.cache_get(ex_key)
    ex_hit = profile is not None
    if not ex_hit:
        try:
            profile, cost, fallback, tripped = _profile_from_pdf(content, row["full_name"], ctx.tenant_id)
            if not fallback:
                llm.cache_set(ex_key, profile, CACHE_TTL_SEC)
        except Exception as e:  # unreadable / corrupt file
            error = f"parse_error: {type(e).__name__}"
            profile = None

    score_hit = False
    if profile:
        cached_score = llm.cache_get(sc_key)
        if cached_score and not fallback:
            score_hit = True
            score, citations, missing = cached_score["score"], cached_score["citations"], cached_score["missing"]
        else:
            score, citations, missing = sc.score_profile(profile["skills_found"], profile["years_exp"],
                                                         row["required_skills"], float(row["min_years"]))
        legacy, _, _ = sc.score_profile(profile["legacy_skills"], profile["legacy_years"],
                                        row["required_skills"], float(row["min_years"]))
        b = sc.band(score)
        sugg = sc.ai_suggestion(b, profile["partial"])
    else:
        score = legacy = None
        citations, missing = [], list(row["required_skills"])
        b, sugg = "D", "MANUAL_REVIEW"

    latency_ms = int((time.perf_counter() - t0) * 1000)
    with tx(ctx) as cur:
        cur.execute(
            "INSERT INTO evaluations (tenant_id, run_id, application_id, score, band, ai_suggestion, legacy_score_4096, "
            "pages_total, pages_parsed, chars_parsed, partial_extraction, years_exp, citations, missing, injection_flag, "
            "pii_redacted_count, extraction_cache_hit, score_cache_hit, cost_usd, model, fallback, latency_ms, error) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING eval_id",
            (ctx.tenant_id, msg["run_id"], row["application_id"], score, b, sugg, legacy,
             profile and profile["pages_total"], profile and profile["pages_parsed"], profile and profile["chars"],
             bool(profile and profile["partial"]), profile and profile["years_exp"], json.dumps(citations),
             json.dumps(missing), bool(profile and profile["injection_flag"]),
             (profile or {}).get("pii_redacted_count", 0), ex_hit, score_hit, cost,
             (profile or {}).get("model") if not ex_hit else "cache", fallback, latency_ms, error))
        eval_id = cur.fetchone()["eval_id"]
        cur.execute("UPDATE applications SET latest_eval_id=%s WHERE application_id=%s", (eval_id, row["application_id"]))
        cur.execute(
            "UPDATE screening_runs SET done = done + %s, failed = failed + %s, "
            "extraction_cache_hits = extraction_cache_hits + %s, score_cache_hits = score_cache_hits + %s, "
            "cost_usd = cost_usd + %s, fallback_used = fallback_used OR %s, status='RUNNING' "
            "WHERE run_id=%s RETURNING done, failed, total",
            (0 if error else 1, 1 if error else 0, int(ex_hit), int(score_hit), cost, fallback, msg["run_id"]))
        prog = cur.fetchone()

    telemetry.emit(ctx, "screening.cv_evaluated", {
        "run_id": msg["run_id"], "band": b, "latency_ms": latency_ms, "extraction_cache_hit": ex_hit,
        "score_cache_hit": score_hit, "token_cost_usd": round(cost, 4), "fallback": fallback,
        "pages_total": profile and profile["pages_total"], "pages_parsed": profile and profile["pages_parsed"],
        "partial": bool(profile and profile["partial"]), "parse_error": bool(error)})
    if profile and profile["partial"]:
        telemetry.emit(ctx, "screening.partial_extraction", {"run_id": msg["run_id"],
                       "pages_total": profile["pages_total"], "pages_parsed": profile["pages_parsed"]})
    if tripped:
        telemetry.emit(ctx, "screening.circuit_open", {"run_id": msg["run_id"], "mode": "DETERMINISTIC_FALLBACK_ACTIVE"})
    if prog["done"] + prog["failed"] >= prog["total"]:
        finalize_run(ctx, msg["run_id"])


def finalize_run(ctx: Ctx, run_id: str) -> None:
    """Tiered routing: frontier rerank only for top-K fresh (non-cached) candidates with score >= 0.55."""
    with tx(ctx) as cur:
        cur.execute("SELECT status FROM screening_runs WHERE run_id=%s FOR UPDATE", (run_id,))
        if cur.fetchone()["status"] == "DONE":
            return
        cur.execute(
            "SELECT eval_id FROM evaluations WHERE run_id=%s AND NOT score_cache_hit AND NOT fallback "
            "AND score >= 0.55 ORDER BY score DESC LIMIT %s", (run_id, RERANK_TOP_K))
        ids = [r["eval_id"] for r in cur.fetchall()]
        if ids:
            cur.execute("UPDATE evaluations SET cost_usd = cost_usd + %s WHERE eval_id = ANY(%s)",
                        (COST_RERANK_PER_CV, ids))
        rerank = round(len(ids) * COST_RERANK_PER_CV, 4)
        cur.execute("UPDATE screening_runs SET cost_usd = cost_usd + %s, status='DONE', finished_at=now() "
                    "WHERE run_id=%s RETURNING *, extract(epoch from (finished_at - created_at)) AS dur",
                    (rerank, run_id))
        run = cur.fetchone()
        # warm the score cache for every fresh, non-fallback evaluation
        cur.execute("SELECT e.score, e.citations, e.missing, d.sha256 FROM evaluations e "
                    "JOIN applications a USING (application_id) JOIN documents d ON d.doc_id=a.doc_id "
                    "WHERE e.run_id=%s AND NOT e.score_cache_hit AND NOT e.fallback AND e.score IS NOT NULL", (run_id,))
        for e in cur.fetchall():
            llm.cache_set(f"sc:{ctx.tenant_id}:{run['jd_hash']}:{e['sha256']}",
                          {"score": float(e["score"]), "citations": e["citations"], "missing": e["missing"]},
                          CACHE_TTL_SEC)
    n = run["total"]
    telemetry.emit(ctx, "screening.batch_completed", {
        "run_id": run_id, "cv_count": n, "failed": run["failed"], "duration_sec": round(float(run["dur"]), 2),
        "token_cost_usd": float(run["cost_usd"]), "cost_per_eval_usd": round(float(run["cost_usd"]) / max(n, 1), 4),
        "extraction_cache_hit_ratio": round(run["extraction_cache_hits"] / max(n, 1), 3),
        "rerank_count": len(ids), "fallback_used": run["fallback_used"]})


def main():
    r = llm.r()
    print("screening worker up, waiting on", QUEUE_KEY, flush=True)
    while True:
        try:
            item = r.brpop(QUEUE_KEY, timeout=5)
        except (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError):
            time.sleep(1)
            continue
        if not item:
            continue
        try:
            process_item(json.loads(item[1]))
        except Exception as e:  # keep the worker alive; job errors are visible in telemetry/db
            print("job failed:", repr(e), flush=True)


if __name__ == "__main__":
    main()
