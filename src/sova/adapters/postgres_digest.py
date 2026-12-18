"""Content digest of a registered public PostgreSQL table (ADR-0004).

The digest is the one the reference adapter and probes have always used: the
row count, and SHA-256 over every row's text form (UTF-8), sorted bytewise
and each prefixed with its length as 8 big-endian bytes. Equal content gives
an equal digest whatever the physical row order, the declared key's
uniqueness or the server's collation.

``table_digest`` normally computes it on the server and transfers only the
count and hash. The server aggregate applies only within the byte budget for
both the relation and its encoded rows. For larger inputs PostgreSQL orders
the bytes and streams them through binary COPY, and the client hashes each row.

A row's text form depends on session settings (time zone, date and interval
style, float digits, bytea output). Two servers with different defaults would
show equal data differently, so both ways pin them for the transaction.
"""

from contextlib import nullcontext

from psycopg import Pipeline, sql

from sova.adapters.row_digest import client_digest as client_digest, ordered_digest
from sova.domain.contracts import ContractError

SERVER_LIMIT_BYTES = 256 * 1024 * 1024
_PIPELINE_BATCH = 16
_SETTINGS = ("SET LOCAL TimeZone TO 'UTC'", "SET LOCAL DateStyle TO 'ISO, YMD'",
             "SET LOCAL IntervalStyle TO 'postgres'", "SET LOCAL extra_float_digits TO 3",
             "SET LOCAL bytea_output TO 'hex'")


def set_portable_row_format(conn):
    """Use one transaction-local text format, independent of server defaults."""
    conn.execute("; ".join(_SETTINGS), prepare=False)


def _relation(table):
    if type(table) is not str or not table:
        raise ContractError("Table name required")
    return sql.Identifier("public", table)


def _server_digest(name):
    return sql.SQL(
        """WITH encoded AS MATERIALIZED (
               SELECT pg_catalog.convert_to(t::pg_catalog.text, 'UTF8') AS b FROM ONLY {} t),
                footprint AS (SELECT count(*) AS rows,
                                     coalesce(sum(pg_catalog.octet_length(b)::bigint + 8), 0) AS bytes
                              FROM encoded)
           SELECT rows, CASE WHEN bytes <= %s THEN (
               SELECT pg_catalog.encode(pg_catalog.sha256(coalesce(pg_catalog.string_agg(
                   pg_catalog.int8send(pg_catalog.octet_length(b)) || b,
                   ''::bytea ORDER BY b), ''::bytea)), 'hex') FROM encoded
           ) END FROM footprint"""
    ).format(name)


def _stream_digest(conn, name):
    with conn.cursor() as cursor, cursor.copy(sql.SQL(
        "COPY (SELECT pg_catalog.convert_to(t::pg_catalog.text, 'UTF8') AS b FROM ONLY {} t ORDER BY b) "
        "TO STDOUT (FORMAT BINARY)"
    ).format(name)) as stream:
        stream.set_types(["bytea"])
        return ordered_digest(row for (row,) in stream.rows())


def _read_digest(conn, name, server_limit_bytes):
    size = conn.execute("SELECT pg_catalog.pg_total_relation_size(%s::pg_catalog.regclass)",
                        (name.as_string(conn),)).fetchone()[0]
    if size <= server_limit_bytes:
        count, digest = conn.execute(_server_digest(name), (server_limit_bytes,)).fetchone()
        if digest is not None:
            return {"rows": count, "sha256": digest}
    return _stream_digest(conn, name)


def table_digest(conn, table, *, server_limit_bytes=SERVER_LIMIT_BYTES):
    """``{"rows", "sha256"}`` of ``table``; on the server when it is small enough."""
    name = _relation(table)
    with conn.transaction():
        set_portable_row_format(conn)
        return _read_digest(conn, name, min(server_limit_bytes, SERVER_LIMIT_BYTES))


def table_digests(conn, tables, *, server_limit_bytes=SERVER_LIMIT_BYTES, within_transaction=False):
    """Read table digests, optionally inside the caller's snapshot.

    The caller owns rollback and transaction-local settings when reusing a snapshot.
    """
    tables = tuple(tables)
    names = {table: _relation(table) for table in tables}
    if len(names) != len(tables):
        raise ContractError("Distinct PostgreSQL table names required")
    server_limit_bytes = min(server_limit_bytes, SERVER_LIMIT_BYTES)
    digests = {}
    if not names:
        return digests
    with nullcontext() if within_transaction else conn.transaction():
        set_portable_row_format(conn)
        if len(names) == 1 or not Pipeline.is_supported():
            return {table: _read_digest(conn, name, server_limit_bytes) for table, name in names.items()}
        for first in range(0, len(tables), _PIPELINE_BATCH):
            batch = tables[first:first + _PIPELINE_BATCH]
            qualified = [names[table].as_string(conn) for table in batch]
            sizes = conn.execute(
                """SELECT pg_catalog.pg_total_relation_size(name::pg_catalog.regclass)
                   FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS t(name, position)
                   ORDER BY position""", (qualified,)
            ).fetchall()
            with conn.pipeline():
                pending = {table: conn.execute(_server_digest(names[table]), (server_limit_bytes,))
                           for table, (size,) in zip(batch, sizes, strict=True)
                           if size is not None and size <= server_limit_bytes}
            for table in batch:
                count, digest = pending[table].fetchone() if table in pending else (None, None)
                digests[table] = {"rows": count, "sha256": digest} if digest is not None else _stream_digest(conn, names[table])
    return digests
