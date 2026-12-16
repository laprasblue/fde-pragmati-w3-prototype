"""HireEventPort -> Silico Bench-Allocation ERP adapter (mock transport, real contract rules).

Rules from the clean data room v2.0:
  - ERP drops every call 01:00-01:30 ICT        -> hold the event, retry after the window
  - ERP answers HTTP 409 on a duplicate event id -> treat as already delivered
  - HMAC-SHA256 signature, idempotency key, versioned schema
"""
import hashlib
import hmac
import json
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Dict, Optional

from ..config import BENCH_ERP_HMAC_SECRET

ICT = timezone(timedelta(hours=7))
LOCK_START, LOCK_END = dtime(1, 0), dtime(1, 30)


def sign(body: Dict) -> str:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256=" + hmac.new(BENCH_ERP_HMAC_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()


class MockBenchErpAdapter:
    name = "BenchErpAdapter (mock)"

    def __init__(self, r):
        self.r = r

    def deliver(self, event: Dict, now: Optional[datetime] = None) -> Dict:
        now = (now or datetime.now(ICT)).astimezone(ICT)
        if LOCK_START <= now.time() < LOCK_END:
            return {"status": "HELD", "result": "ERP nightly lock 01:00-01:30 ICT; retry after 01:30"}
        body = {"schema_version": event["schema_version"], "event_type": event["event_type"],
                "idempotency_key": event["idempotency_key"], "data": event["payload"]}
        signature = sign(body)
        first = self.r.set(f"mock_erp:seen:{event['idempotency_key']}", signature, nx=True, ex=30 * 86400)
        return {"status": "DELIVERED", "result": "HTTP 200" if first else "HTTP 409 duplicate, already applied"}
