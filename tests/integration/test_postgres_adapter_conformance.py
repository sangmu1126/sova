"""The PostgreSQL offline-copy adapter against the provider-neutral conformance kit."""

from adapter_conformance import HandoffAdapterConformance
from adapter_conformance import apply, readback, SEQUENCES
from contextlib import contextmanager
from postgres_world import PostgresWorld
import pytest
from psycopg import sql
from uuid import uuid4

from sova.domain.contracts import ContractError, EffectStatus

pytestmark = pytest.mark.postgres


@contextmanager
def undeclared_login(world, side, *, delegated):
    database, suffix = world.names[side], uuid4().hex[:12]
    member = sql.Identifier("unrecorded_app_" + suffix)
    granted = sql.Identifier("unrecorded_group_" + suffix) if delegated else member
    with world.b["connect"](database) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(member))
        if delegated:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(granted))
            conn.execute(sql.SQL("GRANT {} TO {}").format(granted, member))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), member))
        conn.execute(sql.SQL("GRANT UPDATE (amount) ON public.orders TO {}").format(granted))
    try:
        with world.b["connect"](database) as conn, conn.transaction(force_rollback=True):
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(member))
            if delegated:
                conn.execute(sql.SQL("SET ROLE {}").format(granted))
            assert conn.execute("UPDATE public.orders SET amount=12.50").rowcount > 0
        yield
    finally:
        with world.b["connect"](database) as conn:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(member))
            if delegated:
                conn.execute(sql.SQL("DROP OWNED BY {}").format(granted))
            conn.execute(sql.SQL("DROP ROLE {}").format(member))
            if delegated:
                conn.execute(sql.SQL("DROP ROLE {}").format(granted))


class TestPostgresOfflineCopyConformance(HandoffAdapterConformance):
    @pytest.fixture
    def world(self, business):
        return PostgresWorld(business)

    def test_activation_refuses_nologin_even_when_database_grants_exist(self, world):
        for action in SEQUENCES["offline-copy"]:
            if action == "commit_route":
                break
            apply(world.adapter(), action)
        with world.b["connect"](world.names["tgt"]) as conn:
            conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(world.b["app"])))
        assert readback(world.adapter(), "activate_target") == EffectStatus.UNKNOWN
        assert not world.can_write("target", "app")
        # An observer must never silently make a cluster-wide role LOGIN.
        with world.b["connect"](world.names["tgt"]) as conn:
            assert conn.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=%s",
                                (world.b["app"],)).fetchone() == (False,)


    @pytest.mark.parametrize("grant", [
        "GRANT UPDATE (amount) ON orders TO {}",
        "GRANT USAGE ON SEQUENCE order_number_seq TO {}",
        "GRANT CONNECT ON DATABASE {} TO {}",
    ])
    def test_activation_requires_current_source_fence(self, world, grant):
        self._run(world, "verify_final_state")
        adapter = world.adapter()
        role = sql.Identifier(world.b["batch"])
        args = (sql.Identifier(world.names["src"]), role) if "DATABASE" in grant else (role,)
        with world.b["connect"](world.names["src"]) as conn:
            conn.execute(sql.SQL(grant).format(*args))

        with pytest.raises(ContractError, match="Source write fence"):
            apply(adapter, "activate_target")
        assert not world.can_write("target", "app")
        assert world.route() == world.route_of("source")

    def test_route_change_requires_target_writer_still_ready(self, world):
        self._run(world, "activate_target")
        with world.b["connect"](world.names["tgt"]) as conn:
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                sql.Identifier(world.names["tgt"]), sql.Identifier(world.b["app"])))
        with pytest.raises(ContractError, match="Single writer"):
            apply(world.adapter(), "commit_route")
        assert world.route() == world.route_of("source")

    def test_unregistered_role_switch_blocks_pause_before_affecting_the_app(self, world):
        with undeclared_login(world, "src", delegated=True):
            with pytest.raises(ContractError, match="Unregistered PostgreSQL source writer"):
                apply(world.adapter(), "pause_admission")
            assert world.can_write("source", "app")

    def test_unregistered_target_writer_invalidates_the_final_route_check(self, world):
        self._run(world, "activate_target")
        with undeclared_login(world, "tgt", delegated=False):
            assert readback(world.adapter(), "activate_target") == EffectStatus.UNKNOWN
            with pytest.raises(ContractError, match="Single writer"):
                apply(world.adapter(), "commit_route")
            assert world.route() == world.route_of("source")
