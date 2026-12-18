"""PostgreSQL snapshot + change data capture by logical replication (§16.1, §16.2, §16.5).

The same handoff steps as the offline-copy reference adapter, except that the
data moves before the fence and only the remaining changes are applied inside
it:

* start_sync - checks that every unit table can publish updates and deletes
  (a primary key, a replica identity index or REPLICA IDENTITY FULL; otherwise
  publishing would break the application's UPDATE and DELETE on the source),
  then creates a publication of exactly the unit's tables and a logical slot
  on the source, and a subscription on the target that copies the tables and
  then follows every committed change. It returns once every table is ready.
  Nothing is created when a check fails; the readback says why.
* apply_final_changes - after the fence, waits until the subscription has
  confirmed the source's WAL position taken after the fence (same publisher,
  same slot: §16.2's "final checkpoint applied", not a lag figure), copies the
  sequence positions (logical replication does not carry them), and checks
  the business rows and sequences before removing the subscription, slot and
  publication. An unconfirmed position or a mismatch keeps them for repair.
* every other step is the offline-copy adapter's.

The readback of ``apply_final_changes`` holds only when the content of every
table and every sequence position are equal and no replication object is
left: the target has no second writer when it is activated, and the source
keeps no slot that retains WAL.

A handoff aborted after ``start_sync`` must call ``release_replication()``;
``replication_released()`` reads back that nothing is left. Until then the slot
retains source WAL (bounded only by the server's ``max_slot_wal_keep_size``).

``source_conninfo`` is how the *target server* reaches the source; it is stored
in the target's subscription catalog, so it should carry no password (use a
password file or certificate). It never appears in evidence.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import hashlib
import logging
import time

from psycopg import Pipeline, sql
from psycopg.conninfo import conninfo_to_dict

from sova.adapters.postgres_digest import read_only_digest_snapshot
from sova.adapters.postgres_offline_copy import PostgresOfflineCopyAdapter
from sova.domain.contracts import ContractError

_READY = "r"
_USABLE_WAL_STATES = ("reserved", "extended")
log = logging.getLogger(__name__)


def replication_name(source_db, target_db):
    """One deterministic name per direction for the publication, slot and subscription."""
    digest = hashlib.sha256(f"{source_db}\0{target_db}".encode()).hexdigest()
    return "sova_cdc_" + digest[:24]


class PostgresLogicalReplicationAdapter(PostgresOfflineCopyAdapter):
    def __init__(self, adapter_id, *, source_conninfo, sync_wait_seconds=120.0,
                 final_sync_wait_seconds=30.0, verify_subscription_source=False, final_changes_timing=None, **kwargs):
        super().__init__(adapter_id, **kwargs)
        if type(source_conninfo) is not str or not source_conninfo.strip():
            raise ContractError("The source connection as seen from the target required")
        self.source_conninfo = source_conninfo
        self.verify_subscription_source = verify_subscription_source
        self.replication_reader = conninfo_to_dict(source_conninfo).get("user") if verify_subscription_source else None
        if verify_subscription_source and not self.replication_reader:
            raise ContractError("Registered logical replication requires an explicit source reader")
        self.sync_wait_seconds = sync_wait_seconds
        self.final_sync_wait_seconds = final_sync_wait_seconds
        self.name = replication_name(self.source_db, self.target_db)
        if final_changes_timing is not None and not callable(final_changes_timing):
            raise ContractError("The final replication observer must be callable")
        self.final_changes_timing = final_changes_timing

    # -- observations ----------------------------------------------------------
    @contextmanager
    def _autocommit(self, which):
        """A connection outside a transaction block (publication, subscription
        and slot commands), whatever the connection factory gives."""
        with self.connect(self._db(which)) as conn:
            conn.autocommit = True
            yield conn

    def _wal_level(self):
        with self.connect(self.source_db) as conn:
            return conn.execute("SHOW wal_level").fetchone()[0]

    def _without_identity(self):
        """Unit tables whose updates and deletes cannot be published."""
        names = [t for t, _ in self.tables]
        with self.connect(self.source_db) as conn:
            rows = conn.execute(
                "SELECT c.relname, c.relreplident, "
                "EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.oid AND i.indisprimary), "
                "EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.oid "
                "        AND i.indisreplident) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(%s)", (names,)).fetchall()
        found = {name: (ident == "f" or (ident == "d" and pk) or (ident == "i" and index))
                 for name, ident, pk, index in rows}
        return sorted(n for n in names if not found.get(n, False))

    def _read_publication(self, conn):
        return self._registered_publication(self._publication_rows(conn).fetchone())

    def _publication_rows(self, conn):
        return conn.execute(
            """SELECT NOT p.puballtables AND NOT p.pubviaroot
                      AND p.pubinsert AND p.pubupdate AND p.pubdelete AND p.pubtruncate
                      AND NOT EXISTS (SELECT FROM pg_catalog.pg_publication_namespace n WHERE n.pnpubid=p.oid)
                      AND NOT EXISTS (
                          SELECT FROM pg_catalog.pg_publication_rel r
                          WHERE r.prpubid=p.oid AND (r.prqual IS NOT NULL OR r.prattrs IS NOT NULL)
                      ),
                      ARRAY(SELECT t.schemaname::text || '.' || t.tablename::text
                            FROM pg_catalog.pg_publication_tables t WHERE t.pubname=p.pubname)
               FROM pg_catalog.pg_publication p WHERE p.pubname=%s""",
            (self.name,),
        )

    def _registered_publication(self, row):
        if row is None:
            return None
        tables = sorted(table for table, _ in self.tables)
        if not row[0] or sorted(row[1]) != [f"public.{table}" for table in tables]:
            raise ContractError("Existing logical replication publication differs from the registered PostgreSQL tables")
        return tables

    def _publication(self):
        with self.connect(self.source_db) as conn:
            return self._read_publication(conn)

    def _slot(self):
        with self.connect(self.source_db) as conn:
            return self._read_slot(conn)

    def _read_slot(self, conn):
        return self._registered_slot(self._slot_rows(conn).fetchone())

    def _slot_rows(self, conn):
        return conn.execute(
            "SELECT active, slot_type, plugin, database, temporary, wal_status, safe_wal_size "
            "FROM pg_catalog.pg_replication_slots "
            "WHERE slot_name=%s", (self.name,))

    def _registered_slot(self, row):
        if row is None:
            return None
        if row[1:5] != ("logical", "pgoutput", self.source_db, False):
            raise ContractError("Existing logical replication slot differs from the registered PostgreSQL source")
        return {"active": row[0], "wal_status": row[5], "safe_wal_bytes": row[6]}

    def _source_replication_state(self):
        with self.connect(self.source_db) as conn:
            return self._read_source_replication_state(conn)

    def _read_source_replication_state(self, conn, *, verify_reader=False):
        with conn.pipeline() if Pipeline.is_supported() else nullcontext():
            reader = self._source_reader_rows(conn) if verify_reader and self.replication_reader is not None else None
            publication = self._publication_rows(conn)
            slot = self._slot_rows(conn)
        if reader is not None:
            self._require_registered_reader(reader.fetchone())
        return self._registered_publication(publication.fetchone()), self._registered_slot(slot.fetchone())

    def _subscription(self):
        with self.connect(self.target_db) as conn:
            return self._read_subscription(conn)

    def _read_subscription(self, conn):
        return self._registered_subscription(self._subscription_rows(conn).fetchone())

    def _subscription_rows(self, conn):
        source_matches = sql.SQL("s.subconninfo = %s") if self.verify_subscription_source else sql.SQL("true")
        params = (self.name, self.target_db)
        if self.verify_subscription_source:
            params = (self.source_conninfo, *params)
        return conn.execute(
            sql.SQL("""SELECT s.subenabled, s.subslotname, s.subpublications, {},
                       COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_array(n.nspname, c.relname, r.srsubstate))
                       FROM pg_catalog.pg_subscription_rel r
                       JOIN pg_catalog.pg_class c ON c.oid = r.srrelid
                       JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                       WHERE r.srsubid = s.oid), '[]'::jsonb)
                FROM pg_catalog.pg_subscription s JOIN pg_catalog.pg_database d ON d.oid = s.subdbid
                WHERE s.subname = %s AND d.datname = %s""").format(source_matches), params,
        )

    def _registered_subscription(self, row):
        if row is None:
            return None
        enabled, slot, publications, matches, relations = row
        if matches is not True:
            raise ContractError("Existing subscription differs from the registered PostgreSQL source")
        if (list(publications) != [self.name] or (slot != self.name and (slot is not None or enabled))):
            raise ContractError("Existing subscription does not name the registered publication and slot")
        states = dict.fromkeys(table for table, _ in self.tables)
        for schema, name, state in relations:
            if schema != "public" or name not in states or states[name] is not None:
                raise ContractError("Existing subscription contains tables outside the registered PostgreSQL scope")
            states[name] = state
        return {"enabled": enabled, "slot": slot, "publications": list(publications), "tables": states}

    def replication_released(self):
        """``(released, detail)``: no publication, slot or subscription of this handoff."""
        publication, slot = self._source_replication_state()
        subscription = self._subscription()
        detail = self._replication_presence(publication, slot, subscription)
        return not any(detail.values()), detail

    @staticmethod
    def _replication_presence(publication, slot, subscription):
        return {"publication": publication is not None, "slot": slot is not None,
                "subscription": subscription is not None}

    # -- start_sync --------------------------------------------------------------
    def _verify_source_reader(self):
        if self.replication_reader is None:
            return
        with self.connect(self.source_db) as conn:
            self._require_registered_reader(self._source_reader_rows(conn).fetchone())

    def _source_reader_rows(self, conn):
        return conn.execute(
                """SELECT r.rolcanlogin AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb)
                          AND r.oid<>d.datdba,
                          EXISTS (SELECT FROM pg_catalog.aclexplode(d.datacl) acl
                                  WHERE acl.grantee=r.oid AND acl.privilege_type='CONNECT'),
                          NOT (
                       pg_catalog.has_database_privilege(r.oid, d.oid, 'CREATE')
                       OR pg_catalog.has_schema_privilege(r.oid, 'public', 'CREATE')
                       OR EXISTS (SELECT FROM pg_catalog.pg_roles writer WHERE writer.rolname=ANY(%(writers)s)
                                  AND pg_catalog.pg_has_role(r.oid, writer.oid, 'MEMBER'))
                       OR EXISTS (
                           SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname='public' AND c.relname=ANY(%(tables)s)
                             AND CASE WHEN c.relkind IN ('r','p') THEN
                                 NOT pg_catalog.has_table_privilege(r.oid, c.oid, 'SELECT')
                                 OR pg_catalog.has_table_privilege(r.oid, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                                 OR pg_catalog.has_any_column_privilege(r.oid, c.oid, 'INSERT,UPDATE')
                                 ELSE true END
                       )
                       OR EXISTS (
                           SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname='public' AND CASE WHEN c.relkind='S' THEN
                               pg_catalog.has_sequence_privilege(r.oid, c.oid, 'USAGE,UPDATE')
                               ELSE false END
                       )
                   )
                   FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_database d
                   WHERE r.rolname=%(reader)s AND d.datname=pg_catalog.current_database()""",
                {"reader": self.replication_reader, "writers": list(self.writer_roles),
                 "tables": [table for table, _ in self.tables]},
        )

    @staticmethod
    def _require_registered_reader(reader):
        if reader is None or reader[1] is not True:
            raise ContractError("Replication reader requires explicit CONNECT on the source database")
        if not (reader[0] and reader[2]):
            raise ContractError("Replication reader must be read-only on the registered workload")

    def _require_admission_scope(self, conn):
        if self.replication_reader is not None:
            self._require_registered_reader(self._source_reader_rows(conn).fetchone())
        super()._require_admission_scope(conn)

    def _start_sync(self):
        if self._wal_level() != "logical" or self._without_identity():
            return  # nothing is created; the readback reports why
        self._verify_source_reader()
        subscription = self._subscription()
        if subscription is not None and not subscription["enabled"]:
            return  # leave the disabled subscriber for repair
        if subscription is None:
            with self.connect(self.target_db) as target:
                if self._unsupported_table_topology(target):
                    raise ContractError("PostgreSQL subscription requires registered ordinary, non-inherited tables")
        slot = self._slot()
        if slot is not None and slot["wal_status"] not in _USABLE_WAL_STATES:
            return  # keep a degraded slot for explicit reconciliation
        tables = sql.SQL(", ").join(sql.Identifier("public", t) for t, _ in self.tables)
        with self._autocommit("source") as source:
            if self._unsupported_table_topology(source):
                raise ContractError("PostgreSQL publication requires registered ordinary, non-inherited tables")
            if self._read_publication(source) is None:
                source.execute(sql.SQL("CREATE PUBLICATION {} FOR TABLE {}").format(
                    sql.Identifier(self.name), tables))
            if slot is None:
                # Creating a slot waits for running transactions; never hang on one.
                source.execute(sql.SQL("SET statement_timeout = {}").format(
                    sql.Literal(int(self.sync_wait_seconds * 1000))))
                source.execute("SELECT pg_create_logical_replication_slot(%s, 'pgoutput')",
                               (self.name,))
        if subscription is None:
            with self.connect(self.target_db) as target:
                if self._unsupported_table_topology(target):
                    raise ContractError("PostgreSQL subscription requires registered ordinary, non-inherited tables")
                self._truncate_staged_tables(target)
            with self._autocommit("target") as target:
                # The slot exists already: a subscription to the same cluster may
                # not create it, and the slot must predate the initial copy.
                target.execute(sql.SQL(
                    "CREATE SUBSCRIPTION {} CONNECTION {} PUBLICATION {} WITH "
                    "(create_slot = false, slot_name = {}, copy_data = true, "
                    "enabled = true)").format(
                        sql.Identifier(self.name), sql.Literal(self.source_conninfo),
                        sql.Identifier(self.name), sql.Literal(self.name)))
        deadline = time.monotonic() + self.sync_wait_seconds
        while time.monotonic() < deadline:
            subscription = self._subscription()
            if subscription and all(s == _READY for s in subscription["tables"].values()):
                return
            time.sleep(0.1)

    def _check_start_sync(self):
        wal_level, missing = self._wal_level(), self._without_identity()
        publication, slot = self._source_replication_state()
        subscription = self._subscription()
        tables = sorted(t for t, _ in self.tables)
        holds = (wal_level == "logical" and not missing and publication == tables
                 and slot is not None and slot["wal_status"] in _USABLE_WAL_STATES and subscription is not None
                 and subscription["enabled"] and subscription["slot"] == self.name
                 and subscription["publications"] == [self.name]
                 and all(s == _READY for s in subscription["tables"].values()))
        return holds, {
            "wal_level": wal_level, "tables_without_replica_identity": missing,
            "published_tables": publication, "slot": slot is not None,
            "slot_wal_status": None if slot is None else slot["wal_status"],
            "slot_safe_wal_bytes": None if slot is None else slot["safe_wal_bytes"],
            "subscription_tables": None if subscription is None else subscription["tables"]}

    # -- apply_final_changes -----------------------------------------------------
    def _confirmed_position(self, conn, position):
        row = conn.execute(
            "SELECT confirmed_flush_lsn >= %s::pg_lsn FROM pg_catalog.pg_replication_slots "
            "WHERE slot_name=%s AND database=current_database() AND plugin='pgoutput' "
            "AND slot_type='logical' AND NOT temporary AND wal_status=ANY(%s)",
            (position, self.name, list(_USABLE_WAL_STATES))).fetchone()
        return bool(row and row[0])

    def _caught_up(self, position):
        with self._autocommit("source") as conn:
            return self._confirmed_position(conn, position)

    @contextmanager
    def _measure_final_changes(self, phase):
        if self.final_changes_timing is None:
            yield
            return
        start = time.monotonic_ns()
        try:
            yield
        finally:
            try:
                self.final_changes_timing(phase, time.monotonic_ns() - start)
            except Exception:  # noqa: BLE001 - a diagnostic sink cannot change an effect or its readback
                log.warning("PostgreSQL final changes timing could not be recorded for %s", phase)

    def _apply_final_changes(self):
        with self._measure_final_changes("source_fence"):
            self._require_source_fenced()
        # Retain the authenticated source connection through the final checkpoint.
        # Autocommit makes each slot poll observe current progress.
        with self._autocommit("source") as source:
            with self._measure_final_changes("replication_registration"):
                # Both registered peers must agree before taking the WAL checkpoint.
                with ThreadPoolExecutor(max_workers=1) as readers:
                    target_registration = readers.submit(self._subscription)
                    publication, slot = self._read_source_replication_state(source, verify_reader=True)
                    subscription = target_registration.result()
            enabled = subscription is not None and subscription["enabled"]
            if enabled:
                if publication is None or slot is None or slot["wal_status"] not in _USABLE_WAL_STATES:
                    return
                with self._measure_final_changes("wal_acknowledgement"):
                    position = source.execute("SELECT pg_current_wal_lsn()::text").fetchone()[0]
                    deadline = time.monotonic() + self.final_sync_wait_seconds
                    while not self._confirmed_position(source, position):
                        if time.monotonic() >= deadline:
                            return  # left running for repair; the readback stays UNKNOWN
                        time.sleep(0.05)
        # During a retry there may be no replication objects left. The
        # readback still checks parity independently.
        if subscription is None and publication is None and slot is None:
            return
        if enabled:
            with self._measure_final_changes("sequence_copy"):
                with self.connect(self.target_db) as target:
                    self._copy_sequences(target)
        # Slot progress does not establish that the subscriber's business rows match.
        # Keep the registered channel available for reconciliation until they do.
        with self._measure_final_changes("parity_before_release"):
            equal, _ = self._compare_final_contents(*self._final_contents())
        if equal:
            with self._measure_final_changes("replication_release"):
                self.release_replication()

    def release_replication(self):
        """Remove this handoff's subscription, slot and publication (idempotent)."""
        name = sql.Identifier(self.name)
        with self._autocommit("source") as source:
            with self._autocommit("target") as target:
                # Observe both registrations before either database is changed.
                # Keep the connections checked out through the validated teardown.
                with ThreadPoolExecutor(max_workers=1) as readers:
                    target_registration = readers.submit(self._read_subscription, target)
                    self._read_source_replication_state(source)
                    subscription = target_registration.result()
                if subscription is not None:
                    # Commit disable and detach together, before the separate DROP.
                    # The target must never drop the publisher's slot implicitly.
                    target.execute(sql.SQL(
                        "ALTER SUBSCRIPTION {name} DISABLE; ALTER SUBSCRIPTION {name} SET (slot_name = NONE)"
                    ).format(name=name), prepare=False)
                    target.execute(sql.SQL("DROP SUBSCRIPTION {}").format(name))
            deadline = time.monotonic() + self.session_wait_seconds
            # Autocommit gives each poll a fresh observation on the held
            # source session. Read the exact slot again after the drop.
            while (slot := self._read_slot(source)) is not None:
                if time.monotonic() >= deadline:
                    return  # retain the publication while its sender still holds the slot
                if not slot["active"]:
                    source.execute(
                        "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots "
                        "WHERE slot_name=%s AND database=current_database() AND plugin='pgoutput' AND NOT active",
                        (self.name,))
                    continue
                time.sleep(0.05)
            if self._read_publication(source) is not None:
                source.execute(sql.SQL("DROP PUBLICATION IF EXISTS {}").format(name))

    @staticmethod
    def _compare_final_contents(source_state, target_state):
        source, source_sequences, source_definitions = source_state
        target, target_sequences, target_definitions = target_state
        rows = {t: [source[t]["rows"], target[t]["rows"]] for t in source}
        same_definitions = source_definitions == target_definitions
        return source == target and source_sequences == target_sequences and same_definitions, {
            "rows": rows, "content_equal": source == target,
            "sequences_equal": source_sequences == target_sequences,
            "same_sequence_definitions": same_definitions}

    def _read_checkpoint_peer(self, which):
        def queue_catalog(conn):
            if which == "source":
                return self._publication_rows(conn), self._slot_rows(conn)
            return self._subscription_rows(conn)

        # Slots and sequence positions are live observations. Read the catalog
        # after content and sequence state, even when their queries share a Sync.
        with self.connect(self._db(which)) as conn, read_only_digest_snapshot(conn) as snapshot:
            contents, catalog = self._read_content_snapshot(conn, snapshot, queue_after=queue_catalog)
            if which == "source":
                publication, slot = catalog
                replication = (self._registered_publication(publication.fetchone()),
                               self._registered_slot(slot.fetchone()))
            else:
                replication = self._registered_subscription(catalog.fetchone())
            return contents, replication

    def _check_apply_final_changes(self):
        with self._measure_final_changes("post_release_checkpoint"):
            (source, (publication, slot)), (target, subscription) = self._read_fenced_peers(self._read_checkpoint_peer)
            equal, content = self._compare_final_contents(source, target)
            replication_left = self._replication_presence(publication, slot, subscription)
        return equal and not any(replication_left.values()), {**content, "replication_left": replication_left}

    def _check_verify_final_state(self):
        # The separately admitted step must make a new observation on both peers.
        with self._measure_final_changes("independent_final_state"):
            return super()._check_verify_final_state()
