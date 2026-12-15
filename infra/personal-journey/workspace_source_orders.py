"""Prepare the same isolated order database on either owned cloud peer."""

import os
import secrets
import stat

import psycopg
from psycopg import sql

from sova.qualification.order_schema import SCHEMA, TABLES


DATABASES = {"source": "source_orders", "target": "target_orders"}
ROLE = "orders_user"
REPLICATION_ROLE = "sova_trial_replica"


def grant_workspace_replication_reader(conn, database, password, tables=TABLES):
    if conn.execute("SHOW wal_level").fetchone() != ("logical",):
        raise RuntimeError("The dedicated publisher did not enable logical WAL")
    role = sql.Identifier(REPLICATION_ROLE)
    conn.execute(sql.SQL("CREATE ROLE {} LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE "
                         "NOBYPASSRLS NOINHERIT PASSWORD {}").format(role, sql.Literal(password)))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(
        sql.SQL(", ").join(sql.Identifier("public", table) for table, _ in tables), role))


def retire_workspace_access_key(path):
    """Remove only the private SSH key created in this run's directory."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("Unexpected private workspace SSH key ownership")
    path.unlink()
    return True


def prepare_workspace_orders(config, side="source"):
    """Bind the prestarted application's own password to its restricted role."""
    database = DATABASES.get(side)
    if database is None or config.app != ROLE or config.names["src" if side == "source" else "tgt"] != database:
        raise ValueError("The physical browser peer requires its bounded order database and runtime role")
    if config.replication_trial and side != "source":
        raise ValueError("Only the dedicated cloud source may enable logical replication")
    with psycopg.connect(config.cli_dsn(side, "postgres"), autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}")
            .format(sql.Identifier(ROLE), sql.Literal(config.roles[ROLE]))
        )
        admin.execute("SET statement_timeout TO '45s'")
        admin.execute("REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC")
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(database)))
        admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
        # The handoff opens only the registered database. The target role can
        # exist as a login without any CONNECT privilege on this database.
        if side == "source":
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO orders_user").format(sql.Identifier(database)))
    with psycopg.connect(config.cli_dsn(side, database)) as admin:
        admin.execute(SCHEMA)
        if side == "source":
            admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO orders_user")
            admin.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO orders_user")
        if config.replication_trial:
            password = secrets.token_urlsafe(40)
            grant_workspace_replication_reader(admin, database, password)
            config.roles[REPLICATION_ROLE] = password
