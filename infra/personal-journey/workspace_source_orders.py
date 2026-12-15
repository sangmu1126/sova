"""Prepare the same isolated order database on either owned cloud peer."""

import psycopg
from psycopg import sql

from sova.qualification.order_schema import SCHEMA


DATABASES = {"source": "source_orders", "target": "target_orders"}
ROLE = "orders_user"


def prepare_workspace_orders(config, side="source"):
    """Bind the prestarted application's own password to its restricted role."""
    database = DATABASES.get(side)
    if database is None or config.app != ROLE or config.names["src" if side == "source" else "tgt"] != database:
        raise ValueError("The physical browser peer requires its bounded order database and runtime role")
    with psycopg.connect(config.cli_dsn(side, "postgres"), autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}")
            .format(sql.Identifier(ROLE), sql.SQL("LOGIN" if side == "source" else "NOLOGIN"), sql.Literal(config.roles[ROLE]))
        )
        admin.execute("SET statement_timeout TO '45s'")
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(database)))
        admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO orders_user").format(sql.Identifier(database)))
    with psycopg.connect(config.cli_dsn(side, database)) as admin:
        admin.execute(SCHEMA)
        if side == "source":
            admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO orders_user")
            admin.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO orders_user")
