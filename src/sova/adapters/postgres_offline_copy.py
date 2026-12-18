"""Reference adapter: PostgreSQL-to-PostgreSQL offline copy of one unit (§16.1, §16.5).

It performs the handoff's external effects on two reachable databases and
reads each postcondition back from the databases themselves, never from its
own memory:

* stage_target - the target tables exist with exactly the source's columns,
  types, constraints and triggers, every extension the source uses is
  installed on the target (AT-24), and no writer role can connect to or
  write the target;
* verify_return_target (failback) - the original source still has its tables,
  stays fenced and has no application session;
* start_sync - an initial copy taken while the source still accepts writes,
  marked per table on the target;
* pause_admission - the application role can no longer connect to the source;
* fence_source_writes - no registered writer role (the application, batch
  jobs, ...) holds a write privilege on any source table or has a live session
  there, and no prepared transaction is left that could still commit (§15.5);
* copy_content / apply_final_changes - every table, and the state of every
  sequence (so identifiers are never issued twice, AT-24), is copied inside
  one target transaction; this reference adapter applies the final changes by
  a full re-copy inside the fenced window rather than by change data capture;
* verify_final_state - per-table row count and content digest (independent of
  row order and of whether the declared key is unique), and every sequence's
  position, are equal;
* activate_target - the role can connect to and write the target while the
  source stays fenced (single writer);
* commit_route - the route points at the target.

Every action is idempotent. A postcondition that does not hold is reported as
UNKNOWN: current state alone never proves that an action had no effect
(§14.3). The adapter needs an administrative connection to both databases;
it is a reference for one PostgreSQL profile, not a general data mover.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import time

from psycopg import Pipeline, sql

from sova.adapters.evidence_bounds import bounded
from sova.adapters.postgres_digest import read_only_digest_snapshot, set_portable_row_format, table_digests
from sova.adapters.postgres_row_copy import copy_public_rows
from sova.adapters.row_digest import client_digest
from sova.adapters.postgres_sequences import read_sequence_states
from sova.domain.contracts import ContractError, EffectObservation, EffectStatus, canonical_json

ACTIONS = frozenset({"stage_target", "verify_return_target", "start_sync", "pause_admission",
                     "fence_source_writes", "copy_content", "apply_final_changes",
                     "verify_final_state", "activate_target", "commit_route"})
_MARKS = "sova_handoff_sync_marks"
_WRITE = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")
_SEQUENCE_WRITE_BATCH = 16


def _content_digest(texts):
    """Kept for callers that hold row texts already; see ``postgres_digest``."""
    return client_digest(texts)


class PostgresOfflineCopyAdapter:
    def __init__(self, adapter_id, *, connect, source_db, target_db, app_role, tables,
                 schema_sql, route, writer_roles=None, session_wait_seconds=5.0):
        if not callable(connect) or not all(
            callable(getattr(route, n, None)) for n in ("get", "set")
        ):
            raise ContractError("Administrative connect and a route store required")
        if type(tables) is not tuple or not tables:
            raise ContractError("Tables with their key columns required")
        self.adapter_id = adapter_id
        self.connect, self.route = connect, route
        self.source_db, self.target_db, self.app_role = source_db, target_db, app_role
        # Every registered writer path is fenced; only the application role is
        # activated on the target.
        self.writer_roles = tuple(writer_roles) if writer_roles else (app_role,)
        if app_role not in self.writer_roles:
            raise ContractError("The application role must be a registered writer")
        self.tables, self.schema_sql = tables, schema_sql
        self.session_wait_seconds = session_wait_seconds

    # -- EffectAdapter -------------------------------------------------------
    def validate(self, command):
        if command.adapter_id != self.adapter_id or command.action not in ACTIONS:
            raise ContractError("Unsupported handoff action for this adapter")

    def apply(self, command):
        getattr(self, "_" + command.action)()

    def readback(self, command, now):
        holds, detail = getattr(self, "_check_" + command.action)()
        return EffectObservation(
            command.scope, command.fingerprint,
            EffectStatus.APPLIED if holds else EffectStatus.UNKNOWN, now,
            canonical_json({"action": command.action, **bounded(detail)}, limit=8192))

    # -- helpers ---------------------------------------------------------------
    def _db(self, which):
        return self.source_db if which == "source" else self.target_db

    def _role(self):
        return sql.Identifier(self.app_role)

    def _writers(self):
        return sql.SQL(", ").join(sql.Identifier(r) for r in self.writer_roles)

    def _can_write(self, which, roles=None):
        roles = roles or self.writer_roles
        with self.connect(self._db(which)) as conn:
            return self._table_write_access(conn, roles)

    def _table_write_access(self, conn, roles):
        return self._write_access_by_role(self._table_write_access_rows(conn, roles))

    @staticmethod
    def _write_access_by_role(rows):
        return {f"{role}:{table}": allowed for role, table, allowed in rows}

    def _table_write_access_rows(self, conn, roles):
        # One statement for all roles and protected tables. PostgreSQL's
        # table privilege probe does not include column-level grants.
        return conn.execute(
            """SELECT role, name,
                      has_table_privilege(role::name, relation, %s)
                      OR has_any_column_privilege(role::name, relation, 'INSERT, UPDATE')
               FROM unnest(%s::text[]) AS roles(role)
               CROSS JOIN unnest(%s::text[]) AS tables(name)
               CROSS JOIN LATERAL (SELECT to_regclass('public.' || quote_ident(name))::oid AS relation) AS resolved""",
            (", ".join(_WRITE), list(roles), [t for t, _ in self.tables]))

    def _unregistered_writer(self, conn, allowed=()):
        return self._unregistered_writer_rows(conn, allowed).fetchone()[0]

    def _unregistered_writer_rows(self, conn, allowed):
        # The database administrator is trusted and remains outside the
        # application writer guarantee. An ordinary login must still be
        # checked for write privileges reachable through SET ROLE.
        conn.execute("SET LOCAL statement_timeout='2s'")
        return conn.execute(
            """WITH protected AS MATERIALIZED (
                   SELECT c.oid,c.relkind FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='public' AND
                       (c.relkind='S' OR (c.relkind IN ('r','p') AND c.relname=ANY(%(tables)s)))
               ), connected AS MATERIALIZED (
                   SELECT r.oid FROM pg_catalog.pg_roles r
                   WHERE NOT r.rolsuper AND r.rolname NOT IN (current_user, session_user)
                     AND r.rolname<>ALL(%(allowed)s)
                     AND ((r.rolcanlogin AND pg_catalog.has_database_privilege(r.oid,current_database(),'CONNECT'))
                          OR EXISTS (
                              SELECT FROM pg_catalog.pg_stat_activity a
                              WHERE a.usesysid=r.oid AND a.datname=current_database()
                          ))
               )
               SELECT EXISTS (
                   SELECT FROM connected login, pg_catalog.pg_roles r
                   WHERE (login.oid=r.oid OR pg_catalog.pg_has_role(
                          login.oid,r.oid,CASE WHEN current_setting('server_version_num')::int>=160000
                                               THEN 'SET' ELSE 'MEMBER' END))
                     AND EXISTS (
                         SELECT FROM protected p WHERE CASE WHEN p.relkind='S' THEN
                             pg_catalog.has_sequence_privilege(r.oid,p.oid,'USAGE,UPDATE')
                         ELSE pg_catalog.has_table_privilege(r.oid,p.oid,'INSERT,UPDATE,DELETE,TRUNCATE')
                              OR pg_catalog.has_any_column_privilege(r.oid,p.oid,'INSERT,UPDATE')
                         END
                     )
               )""",
            {"tables": [table for table, _ in self.tables], "allowed": list(allowed)},
        )

    def _can_connect(self, which, roles=None):
        database = self._db(which)
        with self.connect(database) as conn:
            return dict(conn.execute(
                """SELECT role, pg_catalog.has_database_privilege(role::name, %s, 'CONNECT')
                   FROM pg_catalog.unnest(%s::text[]) AS writers(role)""",
                (database, list(roles or self.writer_roles)),
            ).fetchall())

    def _sessions(self, which):
        with self.connect(self._db(which)) as conn:
            return self._read_sessions(conn, which)

    def _read_sessions(self, conn, which):
        return conn.execute(
            "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE usename = ANY(%s) "
            "AND datname=%s", (list(self.writer_roles), self._db(which))).fetchone()[0]

    def _digests(self, which):
        with self.connect(self._db(which)) as conn:
            return table_digests(conn, (table for table, _ in self.tables))

    def _unsupported_table_topology(self, conn):
        return self._unsupported_table_topology_rows(conn).fetchone()[0]

    def _unsupported_table_topology_rows(self, conn):
        return conn.execute(
            """SELECT EXISTS (
                   SELECT FROM pg_catalog.pg_class t
                   JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
                   WHERE n.nspname='public' AND t.relname=ANY(%s)
                     AND (t.relkind<>'r' OR EXISTS (
                         SELECT FROM pg_catalog.pg_inherits i WHERE t.oid IN (i.inhrelid,i.inhparent)
                     ))
               )""", ([table for table, _ in self.tables],),
        )

    def _structure(self, which):
        names = [t for t, _ in self.tables]
        with self.connect(self._db(which)) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL search_path = pg_catalog")
            set_portable_row_format(conn)
            columns = [list(r) for r in conn.execute(
                """SELECT t.relname::text, t.relkind, t.relpersistence, a.attname::text,
                          format_type(a.atttypid, a.atttypmod), a.attnotnull,
                          a.attidentity, a.attgenerated, col_schema.nspname::text, col.collname::text,
                          pg_get_expr(def.adbin, def.adrelid)
                   FROM pg_class t JOIN pg_namespace n ON n.oid = t.relnamespace
                   JOIN pg_attribute a ON a.attrelid = t.oid
                   LEFT JOIN pg_attrdef def ON (def.adrelid, def.adnum) = (t.oid, a.attnum)
                   LEFT JOIN pg_collation col ON col.oid = a.attcollation
                   LEFT JOIN pg_namespace col_schema ON col_schema.oid = col.collnamespace
                   WHERE n.nspname='public' AND t.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
                   ORDER BY t.relname::text COLLATE "C", a.attnum""", (names,))]
            # Constraints carry business rules (e.g. one order per idempotency key);
            # triggers carry behaviour. Both must match, not only the columns.
            constraints = conn.execute(
                "SELECT t.relname::text, pg_get_constraintdef(c.oid), c.convalidated "
                "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE n.nspname='public' AND t.relname = ANY(%s)", (names,))
            columns.extend(["constraint", *row] for row in sorted(constraints))
            triggers = conn.execute(
                "SELECT t.relname::text, pg_get_triggerdef(g.oid), g.tgenabled FROM pg_trigger g "
                "JOIN pg_class t ON t.oid = g.tgrelid JOIN pg_namespace n "
                "ON n.oid = t.relnamespace WHERE NOT g.tgisinternal AND n.nspname='public' "
                "AND t.relname = ANY(%s)", (names,))
            columns.extend(["trigger", *row] for row in sorted(triggers))
            extensions = sorted(r[0] for r in conn.execute("SELECT extname FROM pg_extension"))
            unsupported = self._unsupported_table_topology(conn)
            sequence_definitions = self._sequence_definitions(conn)
        return columns, extensions, unsupported, sequence_definitions

    def _sequence_definitions(self, conn):
        return self._sequence_definition_rows(conn).fetchall()

    @staticmethod
    def _sequence_definition_rows(conn):
        return conn.execute(
            """SELECT c.relname::text, pg_catalog.format_type(s.seqtypid, NULL),
                      s.seqstart, s.seqincrement, s.seqmin, s.seqmax, s.seqcache, s.seqcycle
               FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               JOIN pg_catalog.pg_sequence s ON s.seqrelid=c.oid WHERE n.nspname='public'
               ORDER BY c.relname::text COLLATE "C"
            """,
        )

    @staticmethod
    def _sequence_states(conn, definitions, *, queue_after=None):
        states, following = read_sequence_states(
            conn, "public", (name for name, *_ in definitions), queue_after=queue_after,
        )
        return {name: list(state) for name, state in states.items()}, following

    def _read_content_and_sequences(self, conn, snapshot):
        contents, _ = self._read_content_snapshot(conn, snapshot)
        return contents

    def _read_content_snapshot(self, conn, snapshot, *, queue_after=None):
        digests, definition_rows = snapshot.read_with_metadata(
            (table for table, _ in self.tables), self._sequence_definition_rows,
        )
        definitions = definition_rows.fetchall()
        states, following = self._sequence_states(conn, definitions, queue_after=queue_after)
        return (digests, states, definitions), following

    def _content_and_sequences(self, which):
        with self.connect(self._db(which)) as conn, read_only_digest_snapshot(conn) as read_digests:
            return self._read_content_and_sequences(conn, read_digests)

    def _final_contents(self):
        """Read both fenced peers with independent, read-only connections."""
        return self._read_fenced_peers(self._content_and_sequences)

    @staticmethod
    def _read_fenced_peers(read_peer):
        with ThreadPoolExecutor(max_workers=2) as readers:
            source = readers.submit(read_peer, "source")
            target = readers.submit(read_peer, "target")
            return source.result(), target.result()

    def _revoke_access_statements(self, which):
        writers = self._writers()
        return (
            sql.SQL("REVOKE {} ON ALL TABLES IN SCHEMA public FROM PUBLIC, {}").format(
                sql.SQL(", ").join(sql.SQL(privilege) for privilege in _WRITE), writers),
            # nextval() changes state too: a fenced writer must not draw numbers.
            sql.SQL("REVOKE USAGE, UPDATE ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, {}").format(writers),
            sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC, {}").format(
                sql.Identifier(self._db(which)), writers),
        )

    # -- actions ---------------------------------------------------------------
    def _stage_target(self):
        # A failure while fencing must also undo DDL and any grants in it.
        with self.connect(self.target_db) as conn, conn.transaction():
            conn.execute(self.schema_sql)
            for statement in self._revoke_access_statements("target"):
                conn.execute(statement)

    def _check_stage_target(self):
        with self.connect(self.target_db) as conn:
            present = all(conn.execute("SELECT to_regclass(%s) IS NOT NULL",
                                       (sql.Identifier("public", table).as_string(conn),)).fetchone()[0]
                          for table, _ in self.tables)
        writable = self._can_write("target")
        connect = self._can_connect("target")
        source_cols, source_ext, source_topology, source_sequences = self._structure("source")
        target_cols, target_ext, target_topology, target_sequences = self._structure("target")
        same_columns = source_cols == target_cols
        same_sequences = source_sequences == target_sequences
        missing_extensions = sorted(set(source_ext) - set(target_ext))
        return (present and same_columns and same_sequences and not (missing_extensions or source_topology or target_topology)
                and all(value is False for value in writable.values()) and not any(connect.values())), {
            "tables_present": present, "same_columns": same_columns, "same_sequence_definitions": same_sequences,
            "source_unsupported_table_topology": source_topology, "target_unsupported_table_topology": target_topology,
            "missing_extensions": missing_extensions, "target_writable": writable,
            "target_connectable": connect}

    def _pause_admission(self):
        with self.connect(self.source_db) as conn:
            self._require_admission_scope(conn)
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC, {}").format(
                sql.Identifier(self.source_db), self._writers()))

    def _require_admission_scope(self, conn):
        with conn.pipeline() if Pipeline.is_supported() else nullcontext():
            topology = self._unsupported_table_topology_rows(conn)
            unregistered = self._unregistered_writer_rows(conn, self.writer_roles)
        if topology.fetchone()[0]:
            raise ContractError("PostgreSQL source table topology differs from the supported ordinary-table profile")
        if unregistered.fetchone()[0]:
            raise ContractError("Unregistered PostgreSQL source writer remains")

    def _check_pause_admission(self):
        connect = self._can_connect("source")
        return not any(connect.values()), {"source_connectable": connect}

    def _fence_source_writes(self):
        with self.connect(self.source_db) as conn:
            conn.execute(sql.SQL("; ").join(self._revoke_access_statements("source")), prepare=False)
        # End active sessions only after revocations commit. Each poll observes
        # a new transaction on this same connection, never cached session stats.
        with self.connect(self.source_db) as conn:
            conn.autocommit = True
            conn.execute(
                "SELECT pg_catalog.pg_terminate_backend(pid) FROM pg_catalog.pg_stat_activity "
                "WHERE usename = ANY(%s) AND datname=%s AND pid <> pg_catalog.pg_backend_pid()",
                (list(self.writer_roles), self.source_db))
            deadline = time.monotonic() + self.session_wait_seconds
            while self._read_sessions(conn, "source") and time.monotonic() < deadline:
                time.sleep(0.05)

    def _check_fence_source_writes(self):
        with self.connect(self.source_db) as conn:
            # Queue independent reads, then inspect every result before confirming the fence.
            with conn.pipeline() if Pipeline.is_supported() else nullcontext():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                write_access = self._table_write_access_rows(conn, self.writer_roles)
                writer_state = conn.execute(
                    """SELECT ARRAY(
                           SELECT role FROM unnest(%s::text[]) AS roles(role)
                           WHERE has_database_privilege(role::name, current_database(), 'CONNECT')
                       ), EXISTS (
                           SELECT 1 FROM unnest(%s::text[]) AS roles(role)
                           CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                           WHERE n.nspname = 'public' AND CASE WHEN c.relkind='S' THEN
                                 has_sequence_privilege(role::name, c.oid, 'USAGE, UPDATE') ELSE false END
                       ), (
                           SELECT count(*) FROM pg_stat_activity
                           WHERE usename = ANY(%s) AND datname = current_database()
                       ), (
                           SELECT count(*) FROM pg_prepared_xacts WHERE database = current_database()
                       )""",
                    (list(self.writer_roles), list(self.writer_roles), list(self.writer_roles)),
                )
                other_writers = self._unregistered_writer_rows(conn, self.writer_roles)
                topology = self._unsupported_table_topology_rows(conn)
            writable = self._write_access_by_role(write_access)
            connectable, sequences, sessions, prepared = writer_state.fetchone()
            unregistered_writer = other_writers.fetchone()[0]
            unsupported = topology.fetchone()[0]
        return (all(value is False for value in writable.values())
                and not (connectable or sequences or sessions or prepared or unregistered_writer or unsupported)), {
            "source_writable": writable, "source_connectable_writers": connectable,
            "source_sequence_writes": sequences, "source_sessions": sessions, "source_unregistered_writer": unregistered_writer,
            "source_unsupported_table_topology": unsupported, "prepared_transaction_count": prepared}

    def _require_source_fenced(self):
        fenced, _ = self._check_fence_source_writes()
        if not fenced:
            raise ContractError("Source write fence could not be confirmed")

    def _verify_return_target(self):
        return None  # verification only: the readback is the check

    def _check_verify_return_target(self):
        present, detail = self._check_stage_target()
        sessions = self._sessions("target")
        return present and sessions == 0, {**detail, "target_sessions": sessions}

    def _start_sync(self):
        self._copy_content()
        with self.connect(self.target_db) as conn:
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (table_name text PRIMARY KEY, "
                "copied_at timestamptz NOT NULL)").format(sql.Identifier(_MARKS)))
            conn.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(sql.Identifier(_MARKS)))
            for table, _ in self.tables:
                conn.execute(sql.SQL(
                    "INSERT INTO {} VALUES (%s, clock_timestamp()) ON CONFLICT (table_name) "
                    "DO UPDATE SET copied_at=EXCLUDED.copied_at").format(sql.Identifier(_MARKS)),
                    (table,))

    def _check_start_sync(self):
        with self.connect(self.target_db) as conn:
            exists = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (_MARKS,)).fetchone()[0]
            marked = set() if not exists else {r[0] for r in conn.execute(
                sql.SQL("SELECT table_name FROM {}").format(sql.Identifier(_MARKS)))}
        tables = {t for t, _ in self.tables}
        return tables <= marked, {"synced_tables": sorted(marked & tables)}

    def _apply_final_changes(self):
        self._copy_content()

    def _check_apply_final_changes(self):
        return self._check_copy_content()

    def _physical_tables(self):
        return sql.SQL(", ").join(sql.SQL("ONLY {}").format(sql.Identifier("public", table))
                                  for table, _ in self.tables)

    def _truncate_staged_tables(self, target):
        target.execute(sql.SQL("TRUNCATE {} RESTRICT").format(self._physical_tables()))

    def _copy_content(self):
        with self.connect(self.source_db) as source, self.connect(self.target_db) as target:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            set_portable_row_format(source)
            source.execute(sql.SQL("SET LOCAL lock_timeout='2s'; LOCK TABLE {} IN ACCESS SHARE MODE").format(
                self._physical_tables()), prepare=False)
            with target.transaction():
                set_portable_row_format(target)
                target.execute("SET LOCAL lock_timeout='2s'")
                self._truncate_staged_tables(target)
                copy_public_rows(source, target, self.tables)
                self._copy_sequences(target)

    def _source_sequences(self):
        with self.connect(self.source_db) as source:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            definitions = self._sequence_definitions(source)
            states, _ = self._sequence_states(source, definitions)
            return definitions, states

    def _copy_sequences(self, target):
        """Restore sequence positions inside the transaction that owns the copy."""
        with ThreadPoolExecutor(max_workers=1) as readers:
            source_snapshot = readers.submit(self._source_sequences)
            target_definitions = self._sequence_definitions(target)
            definitions, positions = source_snapshot.result()
        if definitions != target_definitions:
            raise ContractError("PostgreSQL sequence definitions differ")
        if not definitions:
            return
        use_pipeline = Pipeline.is_supported()
        for first in range(0, len(definitions), _SEQUENCE_WRITE_BATCH):
            with target.pipeline() if use_pipeline else nullcontext():
                if first == 0:
                    target.execute("SET LOCAL lock_timeout='2s'")
                for name, _, _, _, _, _, cache, _ in definitions[first:first + _SEQUENCE_WRITE_BATCH]:
                    last, called = positions[name]
                    relation = sql.Identifier("public", name)
                    # RESTART is transactional. Apply nextval to the restarted storage
                    # with one value cached when the source had already used that value.
                    target.execute(sql.SQL("ALTER SEQUENCE {} RESTART WITH {} CACHE {}").format(
                        relation, sql.Literal(last), sql.Literal(1 if called else cache)))
                    if called:
                        target.execute("SELECT pg_catalog.nextval(%s::pg_catalog.regclass)",
                                       (relation.as_string(target),))
                        if cache != 1:
                            target.execute(sql.SQL("ALTER SEQUENCE {} CACHE {}").format(relation, sql.Literal(cache)))

    def _check_copy_content(self):
        source, target = self._digests("source"), self._digests("target")
        rows = {t: [source[t]["rows"], target[t]["rows"]] for t in source}
        return source == target, {"rows": rows, "content_equal": source == target}

    def _verify_final_state(self):
        return None  # measurement only; the readback is the comparison

    def _check_verify_final_state(self):
        (source, source_sequences, source_definitions), (target, target_sequences, target_definitions) = self._final_contents()
        same_definitions = source_definitions == target_definitions
        return source == target and source_sequences == target_sequences and same_definitions, {
            "source": source, "target": target,
            "same_sequence_definitions": same_definitions,
            "sequences": {"source": source_sequences, "target": target_sequences}}

    def _unregistered_target_access(self, conn):
        return conn.execute(
            """SELECT EXISTS (
                   SELECT FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   CROSS JOIN pg_catalog.pg_roles app CROSS JOIN pg_catalog.pg_roles reachable
                   WHERE app.rolname=%s AND n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
                     AND c.relname<>ALL(%s)
                     AND (app.oid=reachable.oid OR pg_catalog.pg_has_role(
                          app.oid,reachable.oid,CASE WHEN current_setting('server_version_num')::int>=160000
                                                    THEN 'SET' ELSE 'MEMBER' END))
                     AND (pg_catalog.has_table_privilege(reachable.oid,c.oid,
                          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                          OR pg_catalog.has_any_column_privilege(reachable.oid,c.oid,
                          'SELECT,INSERT,UPDATE,REFERENCES'))
               )""",
            (self.app_role, [table for table, _ in self.tables]),
        ).fetchone()[0]

    def _activate_target(self):
        self._require_source_fenced()
        with self.connect(self.target_db) as conn:
            if self._unregistered_writer(conn, (self.app_role,)):
                raise ContractError("Unexpected PostgreSQL target writer remains")
            if self._unregistered_target_access(conn):
                raise ContractError("PostgreSQL target application has access outside its registered tables")
            if self._unsupported_table_topology(conn):
                raise ContractError("PostgreSQL target table topology differs from the supported ordinary-table profile")
            tables = sql.SQL(", ").join(sql.Identifier("public", table) for table, _ in self.tables)
            for statement in (
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(self.target_db), self._role()),
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {} TO {}").format(tables, self._role()),
                sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public "
                        "TO {}").format(self._role()),
            ):
                conn.execute(statement)

    def _complete_target_application_grants(self, conn):
        return conn.execute(
            """WITH app_roles AS MATERIALIZED (
                   SELECT reachable.oid FROM pg_catalog.pg_roles app CROSS JOIN pg_catalog.pg_roles reachable
                   WHERE app.rolname=%(role)s AND (app.oid=reachable.oid OR pg_catalog.pg_has_role(
                       app.oid,reachable.oid,CASE WHEN current_setting('server_version_num')::int>=160000
                                                 THEN 'SET' ELSE 'MEMBER' END))
               ) SELECT NOT EXISTS (
                   SELECT FROM pg_catalog.unnest(%(tables)s::text[]) AS registered(name)
                   LEFT JOIN pg_catalog.pg_class t
                     ON t.oid=pg_catalog.to_regclass('public.' || pg_catalog.quote_ident(registered.name))
                   WHERE CASE WHEN t.relkind='r' THEN
                          NOT (pg_catalog.has_table_privilege(%(role)s::name,t.oid,'SELECT')
                               AND pg_catalog.has_table_privilege(%(role)s::name,t.oid,'INSERT')
                               AND pg_catalog.has_table_privilege(%(role)s::name,t.oid,'UPDATE')
                               AND pg_catalog.has_table_privilege(%(role)s::name,t.oid,'DELETE'))
                          OR pg_catalog.has_table_privilege(%(role)s::name,t.oid,'TRUNCATE') ELSE true END
               ) AND NOT EXISTS (
                   SELECT FROM pg_catalog.pg_sequence s JOIN pg_catalog.pg_class c ON c.oid=s.seqrelid
                   JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='public' AND CASE WHEN c.relkind='S' THEN
                           NOT (pg_catalog.has_sequence_privilege(%(role)s::name,c.oid,'USAGE')
                                AND pg_catalog.has_sequence_privilege(%(role)s::name,c.oid,'SELECT'))
                           OR EXISTS (SELECT FROM app_roles
                                      WHERE pg_catalog.has_sequence_privilege(app_roles.oid,c.oid,'UPDATE'))
                       ELSE false END
               )""",
            {"role": self.app_role, "tables": [table for table, _ in self.tables]},
        ).fetchone()[0]

    def _check_activate_target(self):
        # A database grant does not override a cluster role's NOLOGIN. Never
        # change that global role attribute here: it may affect other databases.
        with self.connect(self.target_db) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            target = self._table_write_access(conn, (self.app_role,))
            role = conn.execute(
                "SELECT rolcanlogin, has_database_privilege(oid, current_database(), 'CONNECT') "
                "FROM pg_roles WHERE rolname=%s", (self.app_role,),
            ).fetchone()
            complete_grants = role is not None and self._complete_target_application_grants(conn)
            unexpected_writer = self._unregistered_writer(conn, (self.app_role,))
            outside_access = self._unregistered_target_access(conn)
            unsupported = self._unsupported_table_topology(conn)
        login = role is not None and role[0] is True
        connect = role is not None and role[1] is True
        fenced, source = self._check_fence_source_writes()
        return connect and login and complete_grants and fenced and not (unexpected_writer or outside_access or unsupported), {
            **source, "target_writable": target,
            "target_connectable": connect, "target_role_login": login,
            "target_application_grants_confirmed": complete_grants,
            "target_unexpected_writer": unexpected_writer, "target_unregistered_application_access": outside_access,
            "target_unsupported_table_topology": unsupported}

    def _commit_route(self):
        ready, _ = self._check_activate_target()
        if not ready:
            raise ContractError("Single writer could not be confirmed before route change")
        self.route.set(self.target_db)

    def _check_commit_route(self):
        current = self.route.get()
        if current != self.target_db:
            return False, {"route": current}
        ready, detail = self._check_activate_target()
        return ready, {"route": current, **detail}
