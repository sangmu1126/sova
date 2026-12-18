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

from contextlib import contextmanager, nullcontext

from psycopg import Pipeline, sql
from psycopg.pq import TransactionStatus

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


def _server_digest(conn, name, server_limit_bytes):
    # Keep the row scan in a conditional subquery. A relation over the disk
    # budget must reach the streaming path without materializing any of its rows.
    return conn.execute(sql.SQL(
        """SELECT CASE WHEN pg_catalog.pg_total_relation_size(%s::pg_catalog.regclass) <= %s THEN (
               WITH encoded AS MATERIALIZED (
                   SELECT pg_catalog.convert_to(t::pg_catalog.text, 'UTF8') AS b FROM ONLY {} t
               ), footprint AS (
                   SELECT count(*) AS rows, coalesce(sum(pg_catalog.octet_length(b)::bigint + 8), 0) AS bytes
                   FROM encoded
               )
               SELECT CASE WHEN bytes <= %s THEN pg_catalog.jsonb_build_object('rows', rows, 'sha256', (
                   SELECT pg_catalog.encode(pg_catalog.sha256(coalesce(pg_catalog.string_agg(
                       pg_catalog.int8send(pg_catalog.octet_length(b)) || b,
                       ''::bytea ORDER BY b), ''::bytea)), 'hex') FROM encoded
               )) END FROM footprint
           ) END"""
    ).format(name), (name.as_string(conn), server_limit_bytes, server_limit_bytes))


def _stream_digest(conn, name):
    with conn.cursor() as cursor, cursor.copy(sql.SQL(
        "COPY (SELECT pg_catalog.convert_to(t::pg_catalog.text, 'UTF8') AS b FROM ONLY {} t ORDER BY b) "
        "TO STDOUT (FORMAT BINARY)"
    ).format(name)) as stream:
        stream.set_types(["bytea"])
        return ordered_digest(row for (row,) in stream.rows())


def _read_digest(conn, name, server_limit_bytes):
    digest, = _server_digest(conn, name, server_limit_bytes).fetchone()
    return digest if digest is not None else _stream_digest(conn, name)


def table_digest(conn, table, *, server_limit_bytes=SERVER_LIMIT_BYTES):
    """``{"rows", "sha256"}`` of ``table``; on the server when it is small enough."""
    name = _relation(table)
    with conn.transaction():
        set_portable_row_format(conn)
        return _read_digest(conn, name, min(server_limit_bytes, SERVER_LIMIT_BYTES))


def _relations(tables):
    tables = tuple(tables)
    names = {table: _relation(table) for table in tables}
    if len(names) != len(tables):
        raise ContractError("Distinct PostgreSQL table names required")
    return names


def _read_table_digests(conn, names, server_limit_bytes, queue_metadata=None):
    tables = tuple(names)
    server_limit_bytes = min(server_limit_bytes, SERVER_LIMIT_BYTES)
    if len(names) + (queue_metadata is not None) <= 1 or not names or not Pipeline.is_supported():
        metadata = queue_metadata(conn) if queue_metadata is not None else None
        return {table: _read_digest(conn, name, server_limit_bytes) for table, name in names.items()}, metadata
    digests, metadata = {}, None
    for first in range(0, len(tables), _PIPELINE_BATCH):
        batch = tables[first:first + _PIPELINE_BATCH]
        with conn.pipeline():
            if first == 0 and queue_metadata is not None:
                metadata = queue_metadata(conn)
            pending = {table: _server_digest(conn, names[table], server_limit_bytes) for table in batch}
        for table in batch:
            digest, = pending[table].fetchone()
            digests[table] = digest if digest is not None else _stream_digest(conn, names[table])
    return digests, metadata


def table_digests(conn, tables, *, server_limit_bytes=SERVER_LIMIT_BYTES, within_transaction=False):
    """Read table digests, optionally inside the caller's transaction."""
    names = _relations(tables)
    if not names:
        return {}
    with nullcontext() if within_transaction else conn.transaction():
        set_portable_row_format(conn)
        digests, _ = _read_table_digests(conn, names, server_limit_bytes)
        return digests


class _DigestSnapshot:
    def __init__(self, conn):
        self.conn = conn

    def __call__(self, tables):
        digests, _ = _read_table_digests(self.conn, _relations(tables), SERVER_LIMIT_BYTES)
        return digests

    def read_with_metadata(self, tables, queue_metadata, *, server_limit_bytes=SERVER_LIMIT_BYTES):
        """Queue one read-only catalog cursor alongside the first digest batch."""
        return _read_table_digests(self.conn, _relations(tables), server_limit_bytes, queue_metadata)


@contextmanager
def read_only_digest_snapshot(conn):
    """Bind canonical digest reads to a fresh read-only repeatable snapshot."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ContractError("A fresh PostgreSQL digest transaction is required")
    with conn.transaction():
        setup = ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", *_SETTINGS)
        conn.execute("; ".join(setup), prepare=False)
        yield _DigestSnapshot(conn)
