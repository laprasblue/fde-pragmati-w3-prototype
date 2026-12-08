"""Database access with per-request tenant context (drives PostgreSQL RLS)."""
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import APP_DSN

_pool: Optional[ConnectionPool] = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(APP_DSN, min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True)
    return _pool


@dataclass(frozen=True)
class Ctx:
    tenant_id: str
    tenant_mode: str
    actor_id: str
    actor_role: str
    client_pod_id: Optional[str] = None
    exec_comp_authorized: bool = False


@contextmanager
def tx(ctx: Ctx):
    """One transaction with RLS settings bound via SET LOCAL (never leaks across requests)."""
    with pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.current_tenant_id', %s, true)", (ctx.tenant_id,))
                cur.execute("SELECT set_config('app.client_pod_id', %s, true)", (ctx.client_pod_id or "",))
                cur.execute("SELECT set_config('app.exec_comp_authorized', %s, true)",
                            ("true" if ctx.exec_comp_authorized else "false",))
                yield cur


@contextmanager
def raw():
    """No tenant context: only for tenants/users lookup and telemetry."""
    with pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                yield cur
