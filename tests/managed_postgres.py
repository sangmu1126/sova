"""A managed PostgreSQL in a cloud (RDS, Cloud SQL) as the source of the
business world; the target, a restore scratch and another tenant stay on the
local server (on premises), or on a second managed server in another cloud.

The managed server is administered by its master user, which is not a
superuser there; the writer roles it creates log in with a password.
"""

from uuid import uuid4

from postgres_business import prepare
import psycopg
from psycopg import sql

from sova.adapters.postgres_connections import ReusedConnections


def managed_business(local, remote, password, *, target=None, separate_credentials=False):
    """``target``, when given, is a second managed server that holds the
    target side instead of the local one (a handoff between two clouds)."""
    if separate_credentials and (target is None or remote == target):
        raise ValueError("Database-specific credentials require two independent managed servers")
    suffix = uuid4().hex[:10]
    names = {k: f"{k}_{suffix}" for k in ("src", "tgt", "scratch", "other")}
    app, batch = "orders_app_" + suffix, "orders_batch_" + suffix
    on_target = target or local
    servers = {names["src"]: remote, **{names[k]: on_target for k in ("tgt", "scratch", "other")}}
    secrets = {remote: dict.fromkeys((app, batch), password),
               on_target: dict.fromkeys((app, batch), password if target else None)}
    if separate_credentials:
        secrets = {dsn: {role: uuid4().hex + uuid4().hex for role in (app, batch)} for dsn in (remote, target)}
    for dsn, databases in ((remote, ("src",)), (on_target, ("tgt", "scratch", "other"))):
        with psycopg.connect(dsn, autocommit=True) as admin:
            for role in (app, batch):
                secret = secrets[dsn][role]
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN" + (" PASSWORD {}" if secret else ""))
                              .format(sql.Identifier(role),
                                      *([sql.Literal(secret)] if secret else [])))
            for key in databases:
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(names[key])))
                if key in ("src", "tgt") and not separate_credentials:
                    admin.execute(sql.SQL("COMMENT ON DATABASE {} IS 'approved-zone-a'").format(
                        sql.Identifier(names[key])))
            if "other" in databases:
                admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(names["other"])))

    # The platform's administrative connections are reused (ADR-0004 follow-up);
    # role probes (connect_as) always open a fresh session.
    connect = ReusedConnections(
        lambda database: psycopg.connect(servers[database], dbname=database))

    def connect_as(database, role):
        role_secrets = secrets[servers[database]]
        secret = role_secrets.get(role, None if separate_credentials else role_secrets[app])
        extra = {"password": secret} if secret else {}
        return psycopg.connect(servers[database], dbname=database, user=role, **extra)

    prepare(names, app, batch, connect, connect_as,
            schema_on=(names["src"], names["tgt"], names["scratch"]))
    result = dict(names=names, app=app, batch=batch, connect=connect, connect_as=connect_as,
                  servers=servers, password=password, release=connect.close)
    if separate_credentials:
        result.update(admin_dsns=servers, database_role_passwords={db: secrets[dsn] for db, dsn in servers.items()})
    return result
