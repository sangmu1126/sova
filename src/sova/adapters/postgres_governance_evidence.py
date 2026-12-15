"""Read the PostgreSQL hold history that bounds freshness of independent app evidence."""

from sova.adapters.postgres_governance import PostgresSecurityHolds, lock_security_hold_set


def security_hold_snapshot(conn, lifecycle, application):
    tenant = lifecycle.tenant_id
    lock_security_hold_set(conn, tenant, application)
    holds = PostgresSecurityHolds(lifecycle.connect, tenant_id=tenant)._active(conn, application)
    released_at, = conn.execute("""SELECT max(recorded_at) FROM sova_control.security_hold_events
        WHERE tenant_id=%s AND application_id=%s AND event_kind='released'""", (tenant, application)).fetchone()
    return holds, released_at
