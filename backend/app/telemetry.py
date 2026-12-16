"""PII-free telemetry (Artifact 12).

Event shape: {event_name, ui_trigger, tenant_context{tenant_id, tenant_mode, client_pod_id, actor_hash}, properties{}}
- No raw names, emails, phones, CV text. Actor is a salted hash.
- validate() rejects PII-looking keys or values, so a bad call fails loudly in tests.
"""
import hashlib
import json
from typing import Any, Dict, Optional

from .core.pii import contains_pii_value
from .db import Ctx, raw

FORBIDDEN_KEYS = {"name", "full_name", "email", "phone", "cv_text", "resume_text", "address", "comment"}

ALLOWED_EVENTS = {
    # F4 screening
    "screening.batch_submitted", "screening.batch_acked", "screening.cv_evaluated", "screening.batch_completed",
    "screening.status_changed", "screening.override_logged", "screening.partial_extraction",
    "screening.circuit_open", "pool.search_executed",
    # CB-F1 approvals
    "req.created", "req.budget_checked", "approval.requested", "approval.decided", "approval.escalated",
    "approval.quorum_reached",
    # SI-F5 anonymize & share
    "anon.profile_generated", "anon.export_blocked", "guest.link_created", "guest.link_opened",
    "guest.review_submitted", "guest.link_revoked", "guest.link_denied",
    # FinOps guard, freeze, multi-pod lock, outbox (clean data room v2.0)
    "finops.confirm_required", "finops.batch_confirmed", "req.frozen",
    "pod.submittal_changed", "pod.collision_blocked", "outbox.delivered", "outbox.held",
    # UI
    "ui.view_opened", "ui.filter_changed",
}


def actor_hash(actor_id: str) -> str:
    return "u_" + hashlib.sha256(("pragmati-salt:" + actor_id).encode()).hexdigest()[:12]


def validate(event_name: str, properties: Dict[str, Any]) -> None:
    if event_name not in ALLOWED_EVENTS:
        raise ValueError(f"unknown telemetry event {event_name}")
    bad = FORBIDDEN_KEYS.intersection(k.lower() for k in properties)
    if bad:
        raise ValueError(f"PII key in telemetry: {bad}")
    if contains_pii_value(properties):
        raise ValueError("PII-looking value in telemetry properties")


def emit(ctx: Optional[Ctx], event_name: str, properties: Dict[str, Any] = None, ui_trigger: str = None,
         tenant_override: Dict[str, Any] = None) -> Dict[str, Any]:
    properties = properties or {}
    validate(event_name, properties)
    tc = tenant_override or {
        "tenant_id": ctx.tenant_id, "tenant_mode": ctx.tenant_mode,
        "client_pod_id": ctx.client_pod_id, "actor_hash": actor_hash(ctx.actor_id), "actor_role": ctx.actor_role,
    }
    with raw() as cur:
        cur.execute(
            "INSERT INTO telemetry_events (event_name, ui_trigger, tenant_context, properties) "
            "VALUES (%s,%s,%s,%s) RETURNING event_id, ts",
            (event_name, ui_trigger, json.dumps(tc), json.dumps(properties, default=str)),
        )
        row = cur.fetchone()
    return {"event_id": row["event_id"], "ts": row["ts"].isoformat(), "event_name": event_name,
            "ui_trigger": ui_trigger, "tenant_context": tc, "properties": properties}
