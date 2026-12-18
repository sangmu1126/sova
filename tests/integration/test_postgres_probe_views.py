"""The PostgreSQL write and isolation probes need two views to agree
(ADR-0007): a writer whose login is refused but whose open session still
writes is not denied, and a server the probe cannot reach decides nothing -
neither the write denial nor the isolation of another tenant passes."""

from contextlib import contextmanager
from threading import Barrier, Lock

from adapter_conformance import SEQUENCES, apply
from postgres_business import PROBE_INSERT, TABLES
from postgres_world import PostgresWorld
import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
import pytest

from sova.adapters.postgres_handoff_probes import PostgresHandoffProbes

pytestmark = pytest.mark.postgres


def probes(business, *, connect=None, connect_as=None, writer_roles=None):
    names = business["names"]
    return PostgresHandoffProbes(
        connect_as=connect_as or business["connect_as"],
        admin_connect=connect or business["connect"], source_db=names["src"],
        target_db=names["tgt"], app_role=business["app"], tables=TABLES,
        probe_insert=PROBE_INSERT, writer_roles=writer_roles or (business["app"],))


def test_a_refused_login_with_a_session_still_open_is_not_a_denial(business):
    names, app = business["names"], business["app"]
    administrative_reads = []

    def administrative(database):
        administrative_reads.append(database)
        return business["connect"](database)

    p = probes(business, connect=administrative)
    opened = business["connect_as"](names["src"], app)  # the application's live session
    try:
        with business["connect"](names["src"]) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(app)))
        passed, observation = p.write_denied("source")
        outcome = observation["outcomes"][app]
        assert not passed and outcome["attempt"] == "connection_refused", outcome
        assert outcome["open_sessions"] >= 1 and outcome["writable_tables"], outcome
        with opened.transaction(force_rollback=True):  # what the server's view warned of
            opened.execute(PROBE_INSERT)
    finally:
        opened.close()
    # The session gone and the login still refused: its table rights remain,
    # but nothing can reach them - both views now agree.
    passed, observation = p.write_denied("source")
    assert passed and observation["outcomes"][app]["open_sessions"] == 0, observation
    assert administrative_reads == [names["src"], names["src"]]


def test_writer_logins_overlap_but_probes_roll_back_before_the_catalog_read(business):
    source = business["names"]["src"]
    roles = (business["app"], business["batch"])
    ready = Barrier(len(roles), timeout=5)
    executing = Lock()
    observed_order = []

    class SingleWriterProbe:
        def __init__(self, conn):
            self.conn = conn

        @contextmanager
        def transaction(self, **options):
            assert options == {"force_rollback": True}
            assert executing.acquire(blocking=False)
            try:
                with self.conn.transaction(**options):
                    yield
            finally:
                executing.release()

        def execute(self, query):
            return self.conn.execute(query)

    @contextmanager
    def connect_as(database, role):
        with business["connect_as"](database, role) as conn:
            ready.wait()
            yield SingleWriterProbe(conn)
        observed_order.append(role)

    def administrative(database):
        assert set(observed_order) == set(roles)
        return business["connect"](database)

    before = business["connect"](source)
    with before:
        rows, = before.execute("SELECT count(*) FROM public.orders").fetchone()
    probe = probes(business, connect=administrative, connect_as=connect_as, writer_roles=roles)
    denied, evidence = probe.write_denied("source")
    assert not denied
    assert tuple(evidence["outcomes"]) == roles
    assert all(row["attempt"] == "write_accepted" for row in evidence["outcomes"].values())
    assert all(row["open_sessions"] == 0 for row in evidence["outcomes"].values())
    with business["connect"](source) as conn:
        assert conn.execute("SELECT count(*) FROM public.orders").fetchone() == (rows,)


@pytest.mark.parametrize("caller_transaction", [False, True])
def test_catalog_observation_preserves_the_administrative_connection_mode(business, caller_transaction):
    @contextmanager
    def administrative(database):
        with business["connect"](database) as conn:
            expected = TransactionStatus.IDLE
            if caller_transaction:
                conn.execute("BEGIN READ ONLY")
                expected = TransactionStatus.INTRANS
            assert conn.autocommit is False and conn.info.transaction_status == expected
            yield conn
            assert conn.autocommit is False and conn.info.transaction_status == expected

    denied, evidence = probes(business, connect=administrative).write_denied("source")
    role = evidence["outcomes"][business["app"]]
    assert not denied and role["attempt"] == "write_accepted" and role["may_write"]


def test_a_lost_session_after_login_cannot_confirm_write_denial(business):
    class LostSession:
        def __init__(self, conn):
            self.conn = conn

        def transaction(self, **options):
            return self.conn.transaction(**options)

        def execute(self, statement):
            self.conn.close()
            return self.conn.execute(statement)

    @contextmanager
    def loses_connection(database, role):
        with business["connect_as"](database, role) as conn:
            yield LostSession(conn)

    passed, observation = probes(business, connect_as=loses_connection).write_denied("source")
    assert not passed
    assert observation["outcomes"][business["app"]] == {"attempt": "undecided:session_lost"}


def test_an_unreachable_server_decides_nothing(business):
    def nowhere(*args):
        return psycopg.connect(host="127.0.0.1", port=1, connect_timeout=2, user="nobody",
                               dbname="nowhere")

    p = probes(business, connect=nowhere, connect_as=nowhere)
    passed, observation = p.write_denied("source")
    assert not passed and observation["outcomes"][business["app"]] == {
        "attempt": "undecided:unreachable"}
    passed, observation = p.cross_tenant_denied(business["names"]["other"])
    assert not passed and observation["outcome"] == "undecided:unreachable"


@pytest.mark.parametrize("shadow_schema", [False, True])
def test_column_write_grant_keeps_the_authority_gate_closed(business, shadow_schema):
    source, app = business["names"]["src"], business["app"]
    with business["connect"](source) as admin:
        admin.execute(sql.SQL("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM {}")
                      .format(sql.Identifier(app)))
        admin.execute(sql.SQL("GRANT UPDATE (amount) ON orders TO {}").format(sql.Identifier(app)))
        if shadow_schema:
            admin.execute("CREATE SCHEMA handoff_shadow")
            admin.execute("CREATE TABLE handoff_shadow.orders (id bigint PRIMARY KEY)")

    @contextmanager
    def administrative(database):
        with business["connect"](database) as conn:
            if shadow_schema:
                conn.execute("SET search_path TO handoff_shadow, public")
            yield conn

    passed, observation = probes(business, connect=administrative).write_denied("source")
    outcome = observation["outcomes"][app]
    assert not passed
    assert outcome["attempt"] == "write_privilege_denied"
    assert outcome["may_write"] and outcome["writable_tables"] == ["orders"]


def test_another_tenants_database_is_refused_by_the_server(business):
    passed, observation = probes(business).cross_tenant_denied(business["names"]["other"])
    assert passed and observation == {"probe": "cross_tenant_denied",
                                      "outcome": "connection_refused",
                                      "connect_granted": False}


def test_cold_start_requires_source_unavailability_beyond_the_application_fence(business):
    world = PostgresWorld(business)
    adapter = world.adapter()
    for action in SEQUENCES["offline-copy"]:
        apply(adapter, action)
    p = probes(business)

    passed, observation = p.cold_start_without_source()
    assert not passed
    assert observation["source_application_reachable"] is False
    assert observation["source_administrative_reachable"] is True
    assert observation["target"] == "write_accepted"

    database = sql.Identifier(business["names"]["src"])
    with business["connect"]("postgres") as administrator:
        administrator.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(database))
    try:
        passed, observation = p.cold_start_without_source()
        assert passed and observation["source"] == "unreachable"
        assert observation["source_application_reachable"] is False
        assert observation["source_administrative_reachable"] is False
        assert observation["target"] == "write_accepted"
    finally:
        with business["connect"]("postgres") as administrator:
            administrator.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(database))
