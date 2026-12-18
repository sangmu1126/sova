"""Independent probes for a PostgreSQL handoff (§16.3, §15.5, §28.2).

Probes observe the databases separately from the adapter that changed them.
Write denial needs two views to agree (ADR-0007): an attempt - the role
connects and makes a real write inside a transaction that is always rolled
back - and the server's own account of the role, as the administrator reads
it: whether it may change a unit table, and whether it can get a session to
do it (log in and connect, or one already open). A refused statement, or a
refused connection on a server the administrator reaches, that the server's
view agrees with is a denial. A connection that fails on a server the
administrator cannot reach decides nothing (psycopg gives no SQLSTATE for a
refused connection, so reachability tells a refusal from a network fault).
A connection lost after login cannot confirm that a write was denied.
Content probes compare row sets by an ordered SHA-256 over each row's text
form. Each probe returns ``(passed, observation)``; the
observation is what a signed evidence record's artifact digest is taken over.

These probes measure a local reference profile. Transport encryption is
reported as observed (``ssl`` on the server), not assumed.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
import hashlib
from threading import Lock

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from sova.adapters.postgres_digest import read_only_digest_snapshot, set_portable_row_format, table_digest
from sova.adapters.postgres_row_copy import copy_public_rows
from sova.domain.contracts import ContractError, canonical_json


def artifact_digest(observation):
    return hashlib.sha256(canonical_json(observation, limit=65536).encode()).hexdigest()


class PostgresHandoffProbes:
    def __init__(self, *, connect_as, admin_connect, source_db, target_db, app_role, tables,
                 probe_insert, writer_roles=None):
        if not callable(connect_as) or not callable(admin_connect):
            raise ContractError("Application-role and administrative connections required")
        self.connect_as, self.admin_connect = connect_as, admin_connect
        self.source_db, self.target_db, self.app_role = source_db, target_db, app_role
        self.tables, self.probe_insert = tables, probe_insert
        # Every registered writer path is probed, not only the application.
        self.writer_roles = tuple(writer_roles) if writer_roles else (app_role,)

    def _db(self, which):
        return self.source_db if which == "source" else self.target_db

    def _reachable(self, database):
        try:
            with self.admin_connect(database) as conn:
                conn.execute("SELECT 1")
            return True
        except psycopg.OperationalError:
            return False

    def _attempt_write(self, which, role, *, write_lock=None):
        database = self._db(which)
        connected = False
        try:
            with self.connect_as(database, role) as conn:
                connected = True
                with write_lock if write_lock is not None else nullcontext(), conn.transaction(force_rollback=True):
                    conn.execute(self.probe_insert)
            return True, "write_accepted"
        except psycopg.errors.InsufficientPrivilege:
            return False, "write_privilege_denied" if connected else "login_unconfirmed"
        except psycopg.OperationalError:
            return False, "undecided:session_lost" if connected else "login_unconfirmed"

    def _try_write(self, which, role=None):
        """True when a real write by ``role`` (default: the application) would commit."""
        wrote, attempt = self._attempt_write(which, role or self.app_role)
        if attempt == "login_unconfirmed":
            attempt = "connection_refused" if self._reachable(self._db(which)) else "undecided:unreachable"
        return wrote, attempt

    def _writer_views(self, which, roles):
        """Read catalog grants and session existence for all tested writer roles."""
        tables = [table for table, _ in self.tables]
        with self.admin_connect(self._db(which)) as conn:
            # This is one read-only catalog snapshot. Preserve an existing
            # transaction if the connection provider already opened one.
            use_autocommit = not conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE
            if use_autocommit:
                conn.autocommit = True
            try:
                rows = conn.execute(
                    """SELECT r.rolname, r.rolcanlogin, has_database_privilege(r.oid, current_database(), 'CONNECT'),
                        (SELECT count(*) FROM pg_stat_activity a
                         WHERE a.usename=r.rolname AND a.datname=current_database()),
                        ARRAY(SELECT name FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(name, ref, ordinal)
                              CROSS JOIN LATERAL (SELECT to_regclass(ref)::oid AS relation) AS resolved
                              WHERE has_table_privilege(r.oid, relation, 'INSERT,UPDATE,DELETE,TRUNCATE')
                                 OR has_any_column_privilege(r.oid, relation, 'INSERT,UPDATE')
                              ORDER BY ordinal)
                    FROM pg_roles r WHERE r.rolname::text=ANY(%s::text[])""",
                    (tables, [sql.Identifier("public", table).as_string(conn) for table in tables], list(roles)),
                ).fetchall()
            finally:
                if use_autocommit and not conn.closed and not conn.broken:
                    conn.autocommit = False
        views = {role: {"may_write": False, "role_exists": False} for role in roles}
        for role, can_login, can_connect, sessions, writable in rows:
            session = bool(can_login and can_connect) or sessions > 0
            views[role] = {"may_write": bool(writable) and session, "writable_tables": writable,
                           "can_log_in": can_login, "can_connect": can_connect, "open_sessions": sessions}
        return views

    def _writer_attempts(self, which):
        if len(self.writer_roles) == 1:
            role, = self.writer_roles
            return {role: self._attempt_write(which, role)}

        # Establish independent authenticated sessions concurrently. If a fence
        # is ineffective, keep probe SQL and its rollback serialized.
        attempt = partial(self._attempt_write, which, write_lock=Lock())
        with ThreadPoolExecutor(max_workers=min(4, len(self.writer_roles))) as observers:
            return dict(zip(self.writer_roles, observers.map(attempt, self.writer_roles), strict=True))

    def write_denied(self, which):
        attempts = self._writer_attempts(which)
        decidable = tuple(role for role, (_, attempt) in attempts.items() if not attempt.startswith("undecided"))
        try:
            # A catalog read establishes reachability and the role's grants
            # together. A failed application login is insufficient on its own.
            views = self._writer_views(which, decidable) if decidable else {}
        except psycopg.OperationalError:
            views = {}
            for role in decidable:
                if not attempts[role][0]:
                    attempts[role] = (False, "undecided:unreachable")
        for role in decidable:
            if attempts[role][1] == "login_unconfirmed":
                attempts[role] = (False, "connection_refused")
        denied = all(not wrote and attempt in ("write_privilege_denied", "connection_refused")
                     and not views[role]["may_write"] for role, (wrote, attempt) in attempts.items())
        return denied, {"probe": "write_denied", "database": self._db(which), "outcomes": {
            role: {"attempt": attempt, **views.get(role, {})} for role, (_, attempt) in attempts.items()
        }}

    def cold_start_without_source(self):
        """A fresh target write while both registered source connections fail."""
        try:
            with self.connect_as(self.source_db, self.app_role) as conn:
                conn.execute("SELECT 1")
            application_reachable = True
        except psycopg.OperationalError:
            application_reachable = False
        administrative_reachable = self._reachable(self.source_db)
        source_reachable = application_reachable or administrative_reachable
        wrote, outcome = self._try_write("target")
        return not source_reachable and wrote, {
            "probe": "cold_start_without_source",
            "source": "reachable" if source_reachable else "unreachable",
            "source_application_reachable": application_reachable,
            "source_administrative_reachable": administrative_reachable,
            "target": outcome,
        }

    def single_writer(self):
        target, target_outcome = self._try_write("target")
        source_denied, source = self.write_denied("source")
        return target and source_denied, {"probe": "single_writer",
                                          "target": target_outcome,
                                          "source": source["outcomes"]}

    def _rows(self, which, table, *, database=None):
        """Content as a multiset: row texts sorted bytewise and length-framed, so
        neither physical order nor a non-unique key can make equal content
        differ; computed on the server where the table is small enough."""
        with self.admin_connect(database or self._db(which)) as conn:
            return table_digest(conn, table)

    def content_equal(self, table):
        if table not in dict(self.tables):
            raise ContractError("Unregistered table")
        source, target = self._rows("source", table), self._rows("target", table)
        return self._content_observation(table, source, target)

    @staticmethod
    def _content_observation(table, source, target):
        return source == target, {"probe": "content_equal", "table": table,
                                  "source": source, "target": target}

    def compare_contents(self, tables):
        """Measure each registered table in one fresh, read-only snapshot per peer."""
        observations, _ = self._read_data_snapshot(tables, include_order_effects=False)
        return observations

    def compare_contents_and_order_effects(self, tables):
        """Observe order effects in the same target snapshot as its content."""
        return self._read_data_snapshot(tables, include_order_effects=True)

    def _read_data_snapshot(self, tables, *, include_order_effects):
        tables = tuple(tables)
        if not tables or not set(tables) <= dict(self.tables).keys():
            raise ContractError("Registered tables required")

        def read_peer(database, include_order):
            with self.admin_connect(database) as conn, read_only_digest_snapshot(conn) as snapshot:
                if not include_order:
                    return snapshot(tables), None
                digests, rows = snapshot.read_with_metadata(tables, self._order_effect_rows)
                return digests, self._order_effect_observation(*rows.fetchone())

        with ThreadPoolExecutor(max_workers=2) as observers:
            source = observers.submit(read_peer, self.source_db, False)
            target = observers.submit(read_peer, self.target_db, include_order_effects)
            source_digests, _ = source.result()
            target_digests, order_effects = target.result()
        return tuple(self._content_observation(table, source_digests[table], target_digests[table])
                     for table in tables), order_effects

    @staticmethod
    def _order_effect_rows(conn):
        return conn.execute(
            """SELECT
                (SELECT count(*) FROM (SELECT customer, idempotency_key FROM public.orders
                   GROUP BY 1, 2 HAVING count(*) > 1) duplicates),
                (SELECT count(*) FROM public.orders o LEFT JOIN public.idempotency_results r
                   USING (customer, idempotency_key) WHERE r.customer IS NULL)"""
        )

    @staticmethod
    def _order_effect_observation(duplicates, unrecorded):
        return duplicates == 0 and unrecorded == 0, {
            "probe": "order_effects_once", "duplicates": duplicates, "unrecorded": unrecorded}

    def order_effects_once(self):
        """ORDER-01: one confirmed order per customer and idempotency key, each
        with its recorded result, on the database that now holds authority."""
        with self.admin_connect(self.target_db) as conn:
            return self._order_effect_observation(*self._order_effect_rows(conn).fetchone())

    def zone(self, which, allowed):
        with self.admin_connect(self._db(which)) as conn:
            label = conn.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname=%s", (self._db(which),)).fetchone()[0]
        return label in allowed, {"probe": "zone", "database": self._db(which),
                                  "label": label, "allowed": sorted(allowed)}

    def transport_encrypted(self, which):
        """This session's own channel, not the server's setting: the server
        reports the backend's TLS (``pg_stat_ssl``), and this client must
        have verified the certificate chain and host name (``verify-full``).
        A server that merely has TLS enabled says nothing about a connection
        that fell back to plaintext or skipped verification."""
        with self.admin_connect(self._db(which)) as conn:
            row = conn.execute("SELECT ssl, version FROM pg_stat_ssl "
                               "WHERE pid = pg_backend_pid()").fetchone()
            mode = conn.info.get_parameters().get("sslmode") or "default"
        encrypted = bool(row and row[0])
        verified = encrypted and mode == "verify-full"
        return verified, {"probe": "transport_encrypted", "encrypted": encrypted,
                          "tls_version": row[1] if encrypted else None,
                          "client_verification": mode}

    def cross_tenant_denied(self, other_db):
        """The application role cannot connect to another tenant's database: its
        connection is refused by a server the administrator reaches, and that
        server does not grant it ``CONNECT`` there."""
        try:
            with self.connect_as(other_db, self.app_role) as conn:
                conn.execute("SELECT 1")
            return False, {"probe": "cross_tenant_denied", "outcome": "connected"}
        except psycopg.OperationalError:
            pass
        try:
            with self.admin_connect(other_db) as conn:
                granted = conn.execute("SELECT has_database_privilege(%s, current_database(), "
                                       "'CONNECT')", (self.app_role,)).fetchone()[0]
        except psycopg.OperationalError:
            return False, {"probe": "cross_tenant_denied", "outcome": "undecided:unreachable"}
        return not granted, {"probe": "cross_tenant_denied", "outcome": "connection_refused",
                             "connect_granted": granted}

    def restore_drill(self, scratch_db):
        """Restore and verify one consistent read-only source snapshot.

        Comparing the restored copy to later live reads would misclassify a
        concurrent legitimate commit, and READ COMMITTED can mix table epochs.
        The scratch write transaction also keeps verification isolated from
        another drill's subsequent TRUNCATE. This is not a durable backup/PITR.
        """
        if scratch_db in (self.source_db, self.target_db):
            raise ContractError("Restore scratch must be a separate database")
        with self.admin_connect(self.target_db) as source, \
                self.admin_connect(scratch_db) as scratch:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            snapshot, isolation, read_only, actual_source = source.execute(
                "SELECT pg_current_snapshot()::text,current_setting('transaction_isolation'),"
                "current_setting('transaction_read_only'),current_database()").fetchone()
            if isolation != "repeatable read" or read_only != "on":
                raise ContractError("Restore source snapshot configuration invalid")
            if actual_source != self.target_db:
                raise ContractError("Restore source does not match its registered PostgreSQL database")
            actual_scratch = scratch.execute("SELECT current_database()").fetchone()[0]
            if actual_scratch != scratch_db:
                raise ContractError("Restore scratch does not match its registered PostgreSQL database")
            tables = sql.SQL(", ").join(sql.SQL("ONLY {}").format(sql.Identifier("public", table))
                                       for table, _ in self.tables)
            source.execute("SET LOCAL lock_timeout='2s'")
            source.execute(sql.SQL("LOCK TABLE {} IN ACCESS SHARE MODE").format(tables))
            set_portable_row_format(source)
            with scratch.transaction() as restoration:
                set_portable_row_format(scratch)
                scratch.execute("SET LOCAL lock_timeout='2s'")
                scratch.execute(sql.SQL("TRUNCATE {} RESTRICT").format(tables))
                expected = {table: table_digest(source, table) for table, _ in self.tables}
                copy_public_rows(source, scratch, self.tables)
                restored = {table: expected[table] == table_digest(scratch, table) for table, _ in self.tables}
                if not all(restored.values()):
                    raise psycopg.Rollback(restoration)
        return all(restored.values()), {"probe": "restore_drill", "tables": restored,
            "source_snapshot": snapshot, "source_isolation": isolation, "source_read_only": True,
            "source_database": actual_source, "scratch_database": actual_scratch,
            "comparison": "copied_snapshot", "durable_backup_qualified": False}
