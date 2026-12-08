"""Append-only, hash-chained audit log (SBV 7-year bundle).

hash = sha256(prev_hash + canonical_json(entry)). Any edit to a past row breaks the chain,
and the DB trigger blocks UPDATE/DELETE anyway.
"""
import hashlib
import json
from typing import Any, Dict, List

GENESIS = "0" * 64


def _canon(d: Dict[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str)


def write(cur, ctx, entity_type: str, entity_id: str, action: str, payload: Dict[str, Any] = None,
          actor_id: str = None, actor_role: str = None) -> str:
    payload = payload or {}
    actor_id = actor_id or ctx.actor_id
    actor_role = actor_role or ctx.actor_role
    # Serialise writers per tenant so the chain stays linear.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("audit:" + ctx.tenant_id,))
    cur.execute("SELECT hash FROM audit_log WHERE tenant_id=%s ORDER BY seq DESC LIMIT 1", (ctx.tenant_id,))
    row = cur.fetchone()
    prev = row["hash"] if row else GENESIS
    entry = {"tenant_id": ctx.tenant_id, "entity_type": entity_type, "entity_id": entity_id, "action": action,
             "actor_id": actor_id, "actor_role": actor_role, "payload": payload}
    h = hashlib.sha256((prev + _canon(entry)).encode()).hexdigest()
    cur.execute(
        "INSERT INTO audit_log (tenant_id, entity_type, entity_id, action, actor_id, actor_role, payload, prev_hash, hash) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (ctx.tenant_id, entity_type, entity_id, action, actor_id, actor_role, json.dumps(payload, default=str), prev, h),
    )
    return h


def verify_chain(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    prev = GENESIS
    for r in rows:
        entry = {"tenant_id": r["tenant_id"], "entity_type": r["entity_type"], "entity_id": r["entity_id"],
                 "action": r["action"], "actor_id": r["actor_id"], "actor_role": r["actor_role"],
                 "payload": r["payload"]}
        expect = hashlib.sha256((prev + _canon(entry)).encode()).hexdigest()
        if r["prev_hash"] != prev or r["hash"] != expect:
            return {"valid": False, "broken_at_seq": r["seq"]}
        prev = r["hash"]
    return {"valid": True, "rows": len(rows), "head_hash": prev}
