"""The server-side content digest is the client-side one, value for value.

Evidence produced before and after ADR-0004 stays comparable only if the
digest computed by PostgreSQL equals the one computed from streamed rows, for
every kind of value a row's text form can take.
"""

from uuid import uuid4

import psycopg
from psycopg import Pipeline, sql
import pytest

from sova.adapters.postgres_digest import read_only_digest_snapshot, table_digest, table_digests
from sova.adapters.row_digest import client_digest
from sova.domain.contracts import ContractError

pytestmark = pytest.mark.postgres


@pytest.fixture
def database(postgres_database):
    dsn = postgres_database[0]
    name = f"digest_{uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield lambda: psycopg.connect(dsn, dbname=name)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def client_side(conn, table):
    with conn.transaction():
        for setting in ("SET LOCAL TimeZone TO 'UTC'", "SET LOCAL DateStyle TO 'ISO, YMD'",
                        "SET LOCAL IntervalStyle TO 'postgres'",
                        "SET LOCAL extra_float_digits TO 3", "SET LOCAL bytea_output TO 'hex'"):
            conn.execute(setting)
        return client_digest(text for (text,) in conn.execute(
            sql.SQL("SELECT t::text FROM {} t").format(sql.Identifier(table))))


def test_server_and_client_digests_agree_on_every_kind_of_value(database):
    with database() as conn:
        conn.execute("CREATE TABLE mixed (id int, label text, amount numeric, at timestamptz, "
                     "span interval, ratio float8, raw bytea, tags text[], doc jsonb)")
        conn.execute("""INSERT INTO mixed VALUES
            (1, 'plain', 10.50, '2026-11-15 09:00+09', '1 day 2 hours', 0.1, '\\x00ff', '{a,b}',
             '{"k": [1, 2]}'),
            (2, '한글 é 😀', -0.000001, NULL, NULL, 1e300, NULL, NULL, 'null'),
            (2, '한글 é 😀', -0.000001, NULL, NULL, 1e300, NULL, NULL, 'null'),
            (3, NULL, NULL, '1970-01-01 00:00Z', '-3 seconds', 'NaN', '\\x', '{}', '[]'),
            (4, E'tab\\tand\\nnewline', 1e20, 'infinity', '0', '-0', '\\xdeadbeef', '{"x y"}',
             '{"a": "b"}')""")
        conn.execute("CREATE TABLE empty_table (id int)")
        conn.commit()
        for table in ("mixed", "empty_table"):
            server = table_digest(conn, table)
            assert server == client_side(conn, table), table
            # The fallback above the size limit is the same digest.
            assert table_digest(conn, table, server_limit_bytes=0) == server
        assert table_digest(conn, "mixed")["rows"] == 5  # duplicates count


def test_session_settings_cannot_change_the_digest(database):
    with database() as conn:
        conn.execute("CREATE TABLE times (at timestamptz, f float8)")
        conn.execute("INSERT INTO times VALUES ('2026-11-15 00:00Z', 0.1)")
        conn.commit()
        conn.execute("SET TimeZone TO 'Asia/Seoul'")
        conn.execute("SET extra_float_digits TO 0")
        seoul = table_digest(conn, "times")
        conn.execute("SET TimeZone TO 'America/Los_Angeles'")
        conn.execute("SET DateStyle TO 'SQL, DMY'")
        assert table_digest(conn, "times") == seoul


@pytest.mark.parametrize('server_limit_bytes', [0, 256 * 1024 * 1024])
def test_digest_uses_registered_public_table_without_shadowing_or_inheritance(database, server_limit_bytes):
    with database() as conn:
        conn.execute('CREATE TABLE public.records (id bigint)')
        conn.execute('INSERT INTO public.records VALUES (7)')
        expected = table_digest(conn, 'records', server_limit_bytes=server_limit_bytes)
        conn.execute('CREATE TABLE public.other_records () INHERITS (public.records)')
        conn.execute('INSERT INTO public.other_records VALUES (77)')
        assert table_digest(conn, 'records', server_limit_bytes=server_limit_bytes) == expected
        conn.execute('CREATE SCHEMA shadow')
        conn.execute('CREATE TABLE shadow.records (id bigint)')
        conn.execute('INSERT INTO shadow.records VALUES (777)')
        conn.execute('SET LOCAL search_path=shadow,public')
        assert table_digest(conn, 'records', server_limit_bytes=server_limit_bytes) == expected


def test_snapshot_pins_format_and_reads_one_repeatable_read_only_version(database):
    with database() as conn, database() as writer:
        conn.execute("CREATE TABLE orders_snapshot (n int, at timestamptz)")
        conn.execute("INSERT INTO orders_snapshot VALUES (1, '2026-12-01 09:00+09')")
        conn.execute("SET TimeZone TO 'Asia/Seoul'")
        conn.commit()
        expected = table_digest(conn, "orders_snapshot")

        with read_only_digest_snapshot(conn) as read:
            assert conn.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
            assert conn.execute("SHOW TimeZone").fetchone() == ("UTC",)
            assert read(("orders_snapshot",)) == {"orders_snapshot": expected}
            writer.execute("INSERT INTO orders_snapshot VALUES (2, '2026-12-02 09:00+09')")
            writer.commit()
            assert read(("orders_snapshot",)) == {"orders_snapshot": expected}

        assert conn.execute("SHOW TimeZone").fetchone() == ("Asia/Seoul",)
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with pytest.raises(ContractError, match="fresh PostgreSQL digest transaction"), read_only_digest_snapshot(conn):
            pytest.fail("A digest must not reuse a caller's already active transaction")
        conn.rollback()

        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), read_only_digest_snapshot(conn):
            conn.execute("INSERT INTO orders_snapshot VALUES (3, now())")
        with read_only_digest_snapshot(conn) as read:
            assert read(("orders_snapshot",))["orders_snapshot"]["rows"] == 2


@pytest.mark.parametrize("limit", [0, 256 * 1024 * 1024])
def test_snapshot_batches_one_metadata_query_and_keeps_fallback_in_transaction(database, limit):
    tables = tuple(f"orders_catalog_{number}" for number in range(17))
    with database() as conn:
        for number, table in enumerate(tables):
            conn.execute(sql.SQL("CREATE TABLE {} (n int)").format(sql.Identifier(table)))
            conn.execute(sql.SQL("INSERT INTO {} VALUES (%s)").format(sql.Identifier(table)), (number,))
        conn.execute("CREATE SEQUENCE orders_snapshot_sequence START WITH 23")
        conn.commit()
        expected = {table: client_side(conn, table) for table in tables}
        calls = []

        def sequence_definition(snapshot_conn):
            calls.append(snapshot_conn)
            return snapshot_conn.execute(
                "SELECT seqstart, current_setting('transaction_read_only') "
                "FROM pg_catalog.pg_sequence WHERE seqrelid='public.orders_snapshot_sequence'::regclass"
            )

        with read_only_digest_snapshot(conn) as snapshot:
            actual, metadata = snapshot.read_with_metadata(tables, sequence_definition, server_limit_bytes=limit)
            assert metadata.fetchone() == (23, "on")
            assert actual == expected
        assert calls == [conn]


def test_relation_over_disk_budget_skips_the_server_row_scan(database):
    from sova.adapters.postgres_digest import _server_digest

    with database() as conn:
        conn.execute("CREATE TABLE disk_budget_orders (id int)")
        conn.execute("INSERT INTO disk_budget_orders SELECT n FROM generate_series(1, 1000) AS n")
        size, = conn.execute("SELECT pg_total_relation_size('disk_budget_orders')").fetchone()
        assert size > 1

        class Explain:
            def __getattr__(self, name):
                return getattr(conn, name)

            def execute(self, statement, parameters):
                return conn.execute(sql.SQL("EXPLAIN (ANALYZE, FORMAT JSON) ") + statement, parameters)

        for budget, expected_loops in ((1, 0), (size + 100_000, 1)):
            plan, = _server_digest(Explain(), sql.Identifier("public", "disk_budget_orders"), budget).fetchone()
            queue = [plan[0]["Plan"]]
            scans = []
            while queue:
                node = queue.pop()
                if node.get("Relation Name") == "disk_budget_orders":
                    scans.append(node["Actual Loops"])
                queue.extend(node.get("Plans", []))
            assert scans == [expected_loops]

        expected = client_side(conn, "disk_budget_orders")
        assert table_digest(conn, "disk_budget_orders", server_limit_bytes=1) == expected
        assert table_digest(conn, "disk_budget_orders") == expected


def test_compressed_table_streams_when_the_framed_rows_exceed_the_server_budget(database):
    limit = 131072
    copy_cursors = []
    with database() as conn:
        conn.execute("CREATE TABLE compressed_orders (id int, note text)")
        conn.execute("""INSERT INTO compressed_orders
            SELECT (n % 4), repeat('상담', 10000) FROM generate_series(1,64) AS numbers(n)""")
        physical, logical = conn.execute("""SELECT pg_total_relation_size('compressed_orders'),
            sum(octet_length(convert_to(t::text, 'UTF8'))::bigint + 8)
            FROM compressed_orders t""").fetchone()
        assert physical < limit < logical
        expected = client_side(conn, "compressed_orders")

        class ObserveCopy:
            def __getattr__(self, name):
                return getattr(conn, name)

            def cursor(self):
                cursor = conn.cursor()
                copy_cursors.append(cursor)
                return cursor

        assert table_digest(ObserveCopy(), "compressed_orders", server_limit_bytes=limit) == expected
        assert len(copy_cursors) == 1 and copy_cursors[0].closed
        assert table_digest(conn, "compressed_orders") == expected
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_multiple_tables_keep_the_same_digest_in_a_pipeline_and_in_streaming_fallback(database):
    if not Pipeline.is_supported():
        pytest.skip("The PostgreSQL client has no pipeline support")
    batches, streamed = [], []
    with database() as conn:
        conn.execute("CREATE TABLE small_orders (id int, label text)")
        conn.execute("CREATE TABLE large_orders (id int, label text)")
        conn.execute("INSERT INTO small_orders VALUES (1, '한글'), (1, '한글'), (2, NULL)")
        conn.execute("INSERT INTO large_orders SELECT n, repeat('상담', 10000) FROM generate_series(1, 8) AS n")
        conn.commit()
        expected = {table: client_side(conn, table) for table in ("small_orders", "large_orders")}

        class ObservePipeline:
            def __getattr__(self, name):
                return getattr(conn, name)

            def pipeline(self):
                batches.append(True)
                return conn.pipeline()

            def cursor(self):
                streamed.append(True)
                return conn.cursor()

        class ObserveSnapshot(ObservePipeline):
            def transaction(self):
                pytest.fail("Digest opened a savepoint inside the caller's snapshot")

        actual = table_digests(ObservePipeline(), expected, server_limit_bytes=131072)
        assert actual == expected and batches == [True] and streamed == [True]
        with pytest.raises(psycopg.errors.UndefinedTable):
            table_digests(conn, ("small_orders", "unregistered_table"))
        assert conn.execute("SELECT 1").fetchone() == (1,)
        conn.rollback()
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            assert table_digests(ObserveSnapshot(), expected, server_limit_bytes=131072,
                                 within_transaction=True) == expected
        with pytest.raises(psycopg.errors.UndefinedTable), conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            table_digests(ObserveSnapshot(), ("small_orders", "unregistered_table"), within_transaction=True)
        assert conn.execute("SELECT 1").fetchone() == (1,)
