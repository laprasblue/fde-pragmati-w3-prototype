"""PositionBudgetPort: the ATS core asks "is this hire budgeted?" without knowing about HCM.

- PeopleCoreAdapter (Carbon Bank, hcm_coupled): checks hcm_positions in PeopleCore.
- StandaloneAdapter (Silico): no HCM. Budget lives in the client's Bench ERP; we only
  require a client_pod_id. Never inserts dummy HCM rows (kills the 1,900 phantom rows).
"""
from typing import Dict, Optional


class BudgetError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class PeopleCoreAdapter:
    name = "PeopleCoreAdapter"

    def check(self, cur, tenant_id: str, position_ref: Optional[str], client_pod_id: Optional[str]) -> Dict:
        if not position_ref:
            raise BudgetError("ERR_POSITION_REQUIRED", "HCM-integrated tenants must pick a budgeted PeopleCore position")
        cur.execute("SELECT position_id, org_unit_id, title, budget_ledger_id, is_open, confidentiality_tier "
                    "FROM hcm_positions WHERE position_id=%s", (position_ref,))
        pos = cur.fetchone()
        if not pos:
            raise BudgetError("ERR_POSITION_NOT_FOUND", f"Position {position_ref} not found in PeopleCore")
        if not pos["is_open"]:
            raise BudgetError("ERR_POSITION_NOT_BUDGETED", f"Position {position_ref} has no open budget slot")
        return {"adapter": self.name, "position_ref": pos["position_id"], "org_unit_ref": pos["org_unit_id"],
                "budget_ledger_id": pos["budget_ledger_id"], "confidentiality_tier": pos["confidentiality_tier"],
                "ok": True}


class StandaloneAdapter:
    name = "StandaloneAdapter"

    def check(self, cur, tenant_id: str, position_ref: Optional[str], client_pod_id: Optional[str]) -> Dict:
        if not client_pod_id:
            raise BudgetError("ERR_POD_REQUIRED", "Standalone requisitions need a client_pod_id")
        return {"adapter": self.name, "position_ref": None, "org_unit_ref": None,
                "budget_source": "client Bench ERP (external, not checked in pilot)",
                "confidentiality_tier": "standard", "ok": True}


def for_mode(tenant_mode: str):
    return PeopleCoreAdapter() if tenant_mode == "hcm_coupled" else StandaloneAdapter()
