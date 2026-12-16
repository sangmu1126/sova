"""Read-only observation of the existing PostgreSQL order business schema."""

from sova.domain.contracts import ContractError


def observe_orders(journal, connect):
    """Read final results independently in one read-only, repeatable snapshot.

    The caller must stop traffic and finish the handoff before this read.
    A complete SELECT does not prove remote writer fencing or quiescence.
    """
    return observe_order_snapshot(journal.snapshot(), connect)


def observe_order_snapshot(snapshot, connect):
    """Use a frozen client snapshot when the observer runs in another process.

    The observer has a registered connection and reads only the journal's keys.
    An unavailable database is an error, never an empty successful observation.
    """
    with connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return read_order_snapshot(snapshot, conn)


def read_order_snapshot(snapshot, conn):
    """Read business results within an existing registered snapshot."""
    keys = sorted({(row["customer"], row["idempotency_key"]) for row in snapshot["requests"]})
    customers = [customer for customer, _ in keys]
    idempotency_keys = [key for _, key in keys]
    maximum = 2 * len(keys)
    results = conn.execute(
        """WITH selected AS (
               SELECT o.id,k.customer,k.idempotency_key,o.amount,r.result
               FROM unnest(%s::text[],%s::text[]) AS k(customer,idempotency_key)
               LEFT JOIN public.orders o USING (customer,idempotency_key)
               LEFT JOIN public.idempotency_results r USING (customer,idempotency_key)
               WHERE o.id IS NOT NULL OR r.customer IS NOT NULL
               LIMIT %s
           ), effect AS (
               SELECT w.order_id,count(*) AS total,count(*) FILTER (WHERE w.state='done') AS done
               FROM public.work_items w JOIN (SELECT DISTINCT id FROM selected WHERE id IS NOT NULL) keys
                 ON keys.id=w.order_id
               GROUP BY w.order_id
           )
           SELECT s.id,s.customer,s.idempotency_key,s.amount,s.result,coalesce(e.total,0),coalesce(e.done,0)
           FROM selected s LEFT JOIN effect e ON e.order_id=s.id
           ORDER BY s.customer,s.idempotency_key,s.id""",
        (customers, idempotency_keys, maximum + 1),
    ).fetchall()
    if len(results) > maximum:
        raise ContractError("Database receipt rows exceed the observed request bound")

    rows = [
        {"order_id": oid, "customer": customer, "idempotency_key": key,
         "amount": "0" if oid is None else str(amount), "result": result,
         "work_items": total, "done_items": done}
        for oid, customer, key, amount, result, total, done in results
    ]
    return {"scope": snapshot["scope"], "complete": True, "orders": rows}
