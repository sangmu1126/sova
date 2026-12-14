"""Prepare the same isolated order database on either owned cloud peer."""

import psycopg
from psycopg import sql

from sova.qualification.order_schema import SCHEMA


DATABASE = "source_orders"
ROLE = "orders_user"


def prepare_workspace_orders(config):
    """Bind the prestarted application's own password to its restricted role."""
    if config.app != ROLE or config.names["src"] != DATABASE:
        raise ValueError("The physical browser source requires its bounded order database and runtime role")
    with psycopg.connect(config.cli_dsn("source", "postgres"), autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}")
            .format(sql.Identifier(ROLE), sql.Literal(config.roles[ROLE]))
        )
        admin.execute("SET statement_timeout TO '45s'")
        admin.execute("CREATE DATABASE source_orders TEMPLATE template0")
        admin.execute("REVOKE CONNECT ON DATABASE source_orders FROM PUBLIC")
        admin.execute("GRANT CONNECT ON DATABASE source_orders TO orders_user")
    with psycopg.connect(config.cli_dsn("source", DATABASE)) as admin:
        admin.execute(SCHEMA)
        admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO orders_user")
        admin.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO orders_user")
