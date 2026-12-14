"""Copy regular registered relations inside the caller's locked transactions."""

from psycopg import sql

from sova.domain.contracts import ContractError


def _layout(conn, names):
    return conn.execute(
        """SELECT t.relname::text, a.attname::text, a.attgenerated, a.attidentity,
                  tn.nspname::text, ty.typname::text, a.atttypmod
           FROM pg_catalog.pg_class t JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
           JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
           JOIN pg_catalog.pg_type ty ON ty.oid=a.atttypid
           JOIN pg_catalog.pg_namespace tn ON tn.oid=ty.typnamespace
           WHERE n.nspname='public' AND t.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
           ORDER BY t.relname::text COLLATE "C", a.attnum""",
        (names,),
    ).fetchall()


def copy_public_rows(source, target, tables):
    """Stream physical rows, letting PostgreSQL recompute generated values."""
    names = [table for table, _ in tables]
    layout = _layout(source, names)
    if layout != _layout(target, names):
        raise ContractError("PostgreSQL copy column definitions differ")
    writable = {table: [] for table in names}
    for table, column, generated, *_ in layout:
        if not generated:
            writable[table].append(sql.Identifier(column))
    for table, key in tables:
        if not writable[table]:
            raise ContractError("PostgreSQL copy requires an input column for each table")
        relation = sql.Identifier("public", table)
        columns = sql.SQL(", ").join(writable[table])
        read = sql.SQL("COPY (SELECT {} FROM ONLY {} ORDER BY {}) TO STDOUT (ENCODING 'UTF8')").format(
            columns, relation, sql.Identifier(key))
        write = sql.SQL("COPY {} ({}) FROM STDIN (ENCODING 'UTF8')").format(relation, columns)
        with source.cursor().copy(read) as out, target.cursor().copy(write) as into:
            for chunk in out:
                into.write(chunk)
