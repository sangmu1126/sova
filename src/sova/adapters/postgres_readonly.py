"""Common fresh, TLS-bound, nonprivileged read-only PostgreSQL boundary."""

from psycopg.pq import TransactionStatus
from sova.domain.contracts import ContractError


def begin_registered_read(connection, registration):
    if (
        connection.autocommit
        or connection.info.transaction_status != TransactionStatus.IDLE
    ):
        raise ContractError("Fresh non-autocommit snapshot connection required")
    if connection.info.host.startswith("/"):
        if not registration.allow_private_unix_fixture:
            raise ContractError("Unix fixture transport not authorized")
    elif (
        not connection.pgconn.ssl_in_use
        or connection.info.get_parameters().get("sslmode") != "verify-full"
    ):
        raise ContractError("Certificate/hostname-verified PostgreSQL TLS required")
    connection.execute("""SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL statement_timeout='3s';
        SET LOCAL lock_timeout='1s';
        SET LOCAL TIME ZONE 'UTC'""", prepare=False)
    identity = connection.execute(
        """SELECT current_database(),d.oid,c.system_identifier::text,current_user,session_user,
            EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles
                WHERE (rolname=current_user OR pg_catalog.pg_has_role(current_user,oid,'MEMBER'))
                  AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication)
            )
        FROM pg_catalog.pg_database d CROSS JOIN pg_catalog.pg_control_system() c
        WHERE d.datname=current_database()"""
    ).fetchone()
    if identity is None or identity[:-1] != (
        registration.database_name,
        registration.database_oid,
        registration.system_identifier,
        registration.reader_role,
        registration.reader_role,
    ):
        raise ContractError("Database/cluster/reader identity drift")
    if identity[-1]:
        raise ContractError("Privileged database reader rejected")


def require_select_only(connection, oid, *, sequence=False):
    require_select_only_relations(connection, (oid,), sequence=sequence)


def require_select_only_relations(connection, oids, *, sequence=False):
    function = "has_sequence_privilege" if sequence else "has_table_privilege"
    rights = (
        "USAGE,UPDATE"
        if sequence
        else "INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER"
    )
    # Include NOINHERIT memberships: SET ROLE can otherwise elevate a reader.
    column_rights = "" if sequence else (
        "OR pg_catalog.has_any_column_privilege(r.oid,c.oid,'INSERT,UPDATE,REFERENCES')"
    )
    query = f"""SELECT EXISTS(
        SELECT 1 FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_class c
        WHERE c.oid=ANY(%s::oid[]) AND (r.rolname=current_user OR pg_catalog.pg_has_role(current_user,r.oid,'MEMBER'))
          AND (r.oid=c.relowner OR pg_catalog.{function}(r.oid,c.oid,%s) {column_rights}))"""
    if connection.execute(query, (list(oids), rights)).fetchone()[0]:
        raise ContractError(
            "Dataset reader must have SELECT-only rights, including role memberships"
        )
