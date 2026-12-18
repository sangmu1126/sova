"""Qualify an owned PostgreSQL archive and a read-only recovery point."""

from argparse import ArgumentParser
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from shlex import join
import shutil
import signal
import socket
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from qualification_postgres import certificates
from qualification_source_integrity import changed_sources, record_sources
from sova.qualification.order_schema import SCHEMA


_WAL = re.compile(r"(?:[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup)?|[0-9A-F]{8}\.history)")
_TOOLS = ("postgres", "initdb", "pg_basebackup", "pg_verifybackup", "pg_waldump")
_REPO = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def publish_wal(source, vault, name):
    """Install one archive file without replacing an already archived segment."""
    if not _WAL.fullmatch(name):
        raise ValueError("PostgreSQL WAL archive filename required")
    directory = vault.stat()
    if not stat.S_ISDIR(directory.st_mode) or vault.is_symlink() or directory.st_mode & 0o077:
        raise ValueError("The recovery archive must be the private run directory")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as data:
        info = os.fstat(data.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 16 * 1024**2:
            raise ValueError("Bounded PostgreSQL archive file required")
        with NamedTemporaryFile(dir=vault, prefix=".pending-", delete=False) as output:
            temporary = Path(output.name)
            try:
                shutil.copyfileobj(data, output, length=1024**2)
                output.flush()
                os.fsync(output.fileno())
                expected = vault / name
                try:
                    os.link(temporary, expected, follow_symlinks=False)
                except FileExistsError:
                    if expected.is_symlink() or not expected.is_file() or digest(expected) != digest(temporary):
                        raise ValueError("Archived PostgreSQL segment differs from a repeated write")
                os.chmod(expected, 0o400)
                directory_fd = os.open(vault, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                temporary.unlink(missing_ok=True)


def load_wal(vault, catalog_path, name, destination):
    if not _WAL.fullmatch(name):
        raise ValueError("PostgreSQL WAL archive filename required")
    registered = json.loads(catalog_path.read_bytes())
    expected = registered.get(name)
    source = vault / name
    if type(expected) is not str or not re.fullmatch(r"[a-f0-9]{64}", expected):
        # PostgreSQL probes for optional timeline history before finding its WAL.
        return False
    if not source.is_file() or source.is_symlink():
        raise ValueError("Registered WAL segment is missing")
    with source.open("rb") as raw:
        content = raw.read(16 * 1024**2 + 1)
    if len(content) > 16 * 1024**2 or sha256(content).hexdigest() != expected:
        raise ValueError("Registered WAL archive bytes differ")
    with destination.open("xb") as restored:
        restored.write(content)
        restored.flush()
        os.fsync(restored.fileno())
    return True


def config_value(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def runtime(stack, *, pg, root, data, name, log, env, options, replication=False, audit_role=None):
    root.mkdir(mode=0o700)
    certificates(root)
    auth = root / "server/pg_hba.conf"
    ident = root / "server/pg_ident.conf"
    mapping = "sova_fixture_admin mq02-client postgres\n"
    trusted = root / "ca.pem"
    if audit_role:
        audit_client = root / "audit-client"
        audit_client.mkdir(mode=0o700)
        certificates(audit_client, client_common_name="sova-pitr-audit-client")
        trusted = root / "server/trusted-client-ca.pem"
        trusted.write_bytes((root / "ca.pem").read_bytes() + (audit_client / "ca.pem").read_bytes())
        mapping += f"sova_fixture_audit sova-pitr-audit-client {audit_role}\n"
    ident.write_text(mapping)
    auth.write_text(
        "local all all reject\n"
        "hostnossl all all 127.0.0.1/32 reject\n"
        "hostssl all postgres 127.0.0.1/32 cert map=sova_fixture_admin\n"
        + ("hostssl replication snapshot_reader 127.0.0.1/32 scram-sha-256 clientcert=verify-ca\n" if replication else "")
        + (f"hostssl postgres {audit_role} 127.0.0.1/32 cert map=sova_fixture_audit\n" if audit_role else "")
    )
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    settings = {
        "listen_addresses": "127.0.0.1", "port": port, "unix_socket_directories": root,
        "cluster_name": name, "ssl": "on", "ssl_min_protocol_version": "TLSv1.2",
        "ssl_cert_file": root / "server/server.pem", "ssl_key_file": root / "server/server-key.pem",
        "ssl_ca_file": trusted, "hba_file": auth, "ident_file": ident, "shared_buffers": "32MB", "max_connections": 12,
        "fsync": "on", "hot_standby": "on", "archive_mode": "off", **options,
    }
    config = root / "postgresql.conf"
    config.write_text("".join(f"{key} = {config_value(value)}\n" for key, value in settings.items()))
    log.parent.mkdir(mode=0o700, exist_ok=True)
    output = stack.enter_context(log.open("x"))
    process = subprocess.Popen([str(pg / "postgres"), "-D", str(data), "-c", f"config_file={config}"],
                               stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env)

    def stop():
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)
        return process.returncode

    stack.callback(stop)
    dsn = make_conninfo(host="localhost", hostaddr="127.0.0.1", port=port, user="postgres", dbname="postgres",
                        sslmode="verify-full", sslrootcert=str(root / "ca.pem"), sslcert=str(root / "client.pem"),
                        sslkey=str(root / "client-key.pem"), connect_timeout=2)
    return process, dsn, stop


def await_read(dsn, process, sql, expected, seconds=30):
    deadline = monotonic() + seconds
    while monotonic() < deadline and process.poll() is None:
        try:
            with psycopg.connect(dsn) as conn:
                if conn.execute(sql).fetchone() == expected:
                    return
        except psycopg.OperationalError:
            pass
        sleep(.15)
    raise RuntimeError("Owned database did not exhibit the registered recovery state")


def append_orders(conn, key, amount, count):
    suffix = "" if count == 1 else "-"
    with conn.transaction():
        conn.execute("""WITH created_orders AS (
            INSERT INTO orders (id,customer,idempotency_key,amount)
            SELECT nextval('order_number_seq'),'restore-customer',%s ||
                   CASE WHEN %s='' THEN '' ELSE %s || lpad(n::text,6,'0') END,%s::numeric
              FROM generate_series(1,%s::integer) AS batch(n) ORDER BY n
            RETURNING id,customer,idempotency_key
        ), created_jobs AS (
            INSERT INTO work_items (id,order_id,state) SELECT id,id,'done' FROM created_orders
        )
        INSERT INTO idempotency_results (customer,idempotency_key,result)
            SELECT customer,idempotency_key,'confirmed' FROM created_orders""", (key, suffix, suffix, amount, count))


def require_refusal(dsn, **transport):
    try:
        with psycopg.connect(dsn, **transport):
            raise RuntimeError("An unregistered path reached the recovery database")
    except psycopg.OperationalError:
        pass


_AUDIT_ROLE = "sova_source_auditor"
_RESTORE_ROLE = "sova_recovered_auditor"


def audit_transport(runtime_dir):
    client = runtime_dir / "audit-client"
    return {"sslcert": str(client / "client.pem"), "sslkey": str(client / "client-key.pem")}


def prepare_audit(conn, *, tenant, application):
    from sova.service.schema import apply, grant_lifecycle_audit_export

    apply(conn)
    conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(_AUDIT_ROLE)))
    now, = conn.execute("SELECT clock_timestamp()").fetchone()
    grant_lifecycle_audit_export(conn, _AUDIT_ROLE, tenant_id=tenant, application_id=application,
                                 expires_at=now + timedelta(minutes=10))
    return now


def append_audit(conn, record, *, tenant, application):
    conn.execute("""INSERT INTO sova_control.lifecycle_audit
        (tenant_id,application_id,record_id,action,actor_id,revision)
        VALUES (%s,%s,%s,'test_order_committed','fixture-witness',1)""", (tenant, application, record))


def seal_audit(root, dsn, tools, out, start, end, env, *, tenant, application):
    from sova.interfaces.lifecycle_audit import seal_snapshot

    age, keygen = tools
    key, recipient = (root / name for name in ("audit-key", "audit-recipient"))
    with (out / "audit-age.log").open("x") as log:
        subprocess.run([str(keygen), "-o", str(key)], env=env, stdout=log, stderr=log, timeout=20, check=True)
        subprocess.run([str(keygen), "-y", "-o", str(recipient), str(key)], env=env, stdout=log, stderr=log, timeout=20, check=True)
    scope = {"tenant_id": tenant, "application_id": application, "stream_id": "lifecycle-pitr",
             "window_start": start.isoformat(), "window_end": end.isoformat()}
    registration, login, sealed = (root / name for name in ("audit-registration", "audit-login", "audit.age"))
    registration.write_text(json.dumps(scope | {"max_rows": 32, "recipient_file_sha256": digest(recipient)}))
    transport = audit_transport(root / "source")
    login.write_text(make_conninfo(dsn, user=_AUDIT_ROLE, **transport))
    try:
        result = seal_snapshot(registration, digest(registration), login, recipient, age, digest(age), sealed)
        assert result["state"] == "sealed" and result["event_count"] == 2
    finally:
        login.unlink(missing_ok=True)
    require_refusal(dsn, **transport)
    require_refusal(dsn, user=_AUDIT_ROLE)
    require_refusal(dsn, user=_RESTORE_ROLE)
    return scope, sealed, key, result


def compare_recovered_audit(root, peer, source_tls, archive, tools, env, paired_program=None):
    from sova.interfaces.lifecycle_audit import capture_snapshot, compare_archives
    from sova.service.schema import grant_lifecycle_audit_export

    scope, sealed, key, result = archive
    baseline, candidate = (root / name for name in ("audit-before.json", "audit-restored.json"))
    age, _ = tools
    subprocess.run([str(age), "-d", "-i", str(key), "-o", str(baseline), str(sealed)], env=env,
                   check=True, timeout=20, capture_output=True)
    key.unlink()
    require_refusal(peer, user=_AUDIT_ROLE)
    with psycopg.connect(peer) as admin:
        rows = admin.execute("SELECT record_id FROM sova_control.lifecycle_audit ORDER BY event_id").fetchall()
        assert rows == [("base-audit",), ("other-app-data",), ("wal-audit",)]
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(_RESTORE_ROLE)))
        expiry, = admin.execute("SELECT clock_timestamp() + interval '5 minutes'").fetchone()
        grant_lifecycle_audit_export(admin, _RESTORE_ROLE, tenant_id=scope["tenant_id"],
                                     application_id=scope["application_id"], expires_at=expiry)
    transport = audit_transport(root / "audit-verifier")
    connect = partial(psycopg.connect, peer, user=_RESTORE_ROLE, **transport)
    snapshot = capture_snapshot(connect, scope, max_rows=32)
    assert [row["record_id"] for row in snapshot["events"]] == ["base-audit", "wal-audit"]
    require_refusal(peer, user=_RESTORE_ROLE, **audit_transport(source_tls))
    require_refusal(peer, **transport)
    require_refusal(peer, user=_RESTORE_ROLE)
    for query in ("SELECT * FROM sova_control.lifecycle_audit",
                  "DELETE FROM sova_control.lifecycle_audit"):
        try:
            with connect() as reader:
                reader.execute(query)
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise RuntimeError("Recovery verifier can access the underlying audit table")
    try:
        capture_snapshot(connect, scope | {"tenant_id": "other-fixture-tenant"}, max_rows=32)
    except psycopg.errors.InsufficientPrivilege:
        pass
    else:
        raise RuntimeError("Recovery verifier can export an unregistered tenant's audit rows")
    candidate.write_text(json.dumps(snapshot))
    try:
        checked = compare_archives(baseline, result["snapshot_sha256"], candidate, digest(candidate))
        assert checked["state"] == "verified" and checked["matched_records"] == 2
        if paired_program is not None:
            paired_program.seal_audit(baseline, snapshot)
        return checked | {"sealed_sha256": digest(sealed), "outside_scope_and_later_rows_excluded": True,
                          "production_capture_on_isolated_copy": True, "inherited_source_login_refused": True,
                          "foreign_client_certificate_refused": True, "audit_table_access_denied": True,
                          "admin_and_auditor_client_certificates_bound": True}
    finally:
        for path in (baseline, candidate):
            path.unlink(missing_ok=True)


def run_owned(root, out, pg, env, archive_tools=None, replay_store_restart=None, archive_bucket=None, paired_program=None,
              *, orders_per_phase=1, archive_scope=None):
    def run(name, *args, env=env, log_name=None):
        with (out / ((log_name or name) + ".log")).open("x") as log:
            subprocess.run([str(pg / name), *map(str, args)], timeout=40, check=True,
                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env)

    vault, base, data = (root / name for name in ("wal-archive", "base", "data"))
    vault.mkdir(mode=0o700)
    run("initdb", "--pgdata", data, "--no-locale", "--encoding=UTF8", "--data-checksums",
        "--username", "postgres", "--auth-local=reject", "--auth-host=reject")
    command = [sys.executable, str(Path(__file__).resolve())]
    fingerprint, password = "sova-" + uuid4().hex, token_urlsafe(36)
    tenant, application = ((archive_scope["tenant_id"], archive_scope["application_id"])
                           if archive_scope is not None else ("sova-drill", "orders"))
    with ExitStack() as stack:
        source, dsn, stop_source = runtime(stack, pg=pg, root=root / "source", data=data, name="sova-pitr-source",
            log=out / "source.log", env=env, replication=True, audit_role=_AUDIT_ROLE if archive_tools else None, options={
                "wal_level": "replica", "archive_mode": "on", "max_wal_senders": 4,
                "archive_command": join([*command, "archive", str(vault), "%p", "%f"]),
            })
        await_read(dsn, source, "SELECT pg_is_in_recovery()", (False,))
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(SCHEMA)
            if archive_tools:
                audit_start = prepare_audit(conn, tenant=tenant, application=application)
                append_audit(conn, "base-audit", tenant=tenant, application=application)
                append_audit(conn, "other-app-data", tenant="other-fixture-tenant", application=application)
            conn.execute(sql.SQL("CREATE ROLE snapshot_reader REPLICATION LOGIN PASSWORD {}").format(sql.Literal(password)))
            append_orders(conn, "snapshot", "12.34", orders_per_phase)
        replication = make_conninfo(dsn, user="snapshot_reader", dbname="replication")
        # The disposable password reaches only the private child process.
        run("pg_basebackup", "--pgdata", base, "--dbname", replication, "--no-password",
            "--checkpoint=fast", "--wal-method=stream", "--manifest-checksums=SHA256",
            env=env | {"PGPASSWORD": password})
        run("pg_verifybackup", "--exit-on-error", base)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("SELECT pg_switch_wal()")
            append_orders(conn, "after-snapshot", "23.45", orders_per_phase)
            if archive_tools:
                append_audit(conn, "wal-audit", tenant=tenant, application=application)
                audit_end, = conn.execute("SELECT clock_timestamp()").fetchone()
                audit = seal_audit(root, dsn, archive_tools, out, audit_start, audit_end, env,
                                  tenant=tenant, application=application)
                if paired_program is not None:
                    paired_program.enroll(audit[0], audit[3]["snapshot_sha256"])
            recovered_through, = conn.execute("SELECT clock_timestamp()").fetchone()
            location, = conn.execute("SELECT pg_create_restore_point(%s)::text", (fingerprint,)).fetchone()
            segment, = conn.execute("SELECT pg_walfile_name(%s::pg_lsn)", (location,)).fetchone()
            append_orders(conn, "after-recovery-point", "34.56", orders_per_phase)
            if archive_tools:
                append_audit(conn, "outside-point-audit", tenant=tenant, application=application)
            source_required_through_at, = conn.execute("SELECT clock_timestamp()").fetchone()
            source_rows, = conn.execute("SELECT count(*) FROM orders").fetchone()
            assert source_rows == 3 * orders_per_phase
            conn.execute("SELECT pg_switch_wal()")
            original_identity, = conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
        deadline = monotonic() + 15
        while not (vault / segment).is_file() and monotonic() < deadline:
            sleep(.1)
        if not (vault / segment).is_file() or (base / "pg_wal" / segment).exists():
            raise RuntimeError("The requested recovery point must be in an independently archived segment")
        if stop_source() != 0:
            raise RuntimeError("Owned source PostgreSQL did not stop cleanly")
        require_refusal(dsn)
        catalog = {path.name: digest(path) for path in sorted(vault.iterdir())
                   if _WAL.fullmatch(path.name) and path.is_file() and not path.is_symlink()}
        catalog_path = root / "wal-catalog.json"
        catalog_path.write_text(json.dumps(catalog, sort_keys=True))
        # A separate altered copy cannot satisfy the exact archive entry.
        altered = root / "altered-wal"
        altered.mkdir(mode=0o700)
        (altered / segment).write_bytes(b"corrupt fixture")
        for directory in (altered, root):
            try:
                load_wal(directory, catalog_path, segment, root / "unexpected-restored-wal")
            except ValueError:
                pass
            else:
                raise RuntimeError("A changed or missing WAL segment was accepted")
        retained = {}
        if archive_tools:
            from qualification_retained_pitr import exchange

            retained = exchange(root, *archive_tools, env, out, restart=replay_store_restart, audit=audit[1],
                                registered_bucket=archive_bucket, scope=archive_scope)
            run("pg_verifybackup", "--exit-on-error", base, log_name="pg_verifybackup-restored")
            retained["retrieved_base_verified"] = True
            if json.loads(catalog_path.read_bytes()) != catalog:
                raise RuntimeError("The recovered WAL catalogue differs from the source registration")
        restore_options = {"primary_conninfo": "", "restore_command": join([*command, "restore", str(vault), str(catalog_path), "%f", "%p"]),
                           "recovery_target_name": fingerprint, "recovery_target_timeline": "current"}

        def restore_copy(name, action, audit_role=None):
            restored = root / (name + "-data")
            shutil.copytree(base, restored)
            if (restored / "standby.signal").exists():
                raise ValueError("Standalone recovery must not contain a streaming standby registration")
            (restored / "recovery.signal").touch(mode=0o600, exist_ok=False)
            return runtime(stack, pg=pg, root=root / name, data=restored, name="sova-pitr-" + name,
                           log=out / (name + ".log"), env=env, audit_role=audit_role,
                           options=restore_options | {"recovery_target_action": action})

        began = monotonic()
        target, peer, stop_target = restore_copy("target", "pause")
        await_read(peer, target, "SELECT pg_is_in_recovery(),pg_get_wal_replay_pause_state()", (True, "paused"))
        ready_seconds = round(monotonic() - began, 3)
        with psycopg.connect(peer) as conn:
            assert conn.execute("SELECT current_setting('cluster_name'), (SELECT system_identifier FROM pg_control_system()), ssl "
                                "FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() == ("sova-pitr-target", original_identity, True)
            data_rows = conn.execute("SELECT o.id,o.customer,o.idempotency_key,o.amount::text,w.id,w.state,r.result "
                "FROM orders o JOIN work_items w ON o.id=w.order_id "
                "JOIN idempotency_results r USING (customer,idempotency_key) ORDER BY o.id").fetchall()
            expected_rows = []
            for phase, amount in (("snapshot", "12.34"), ("after-snapshot", "23.45")):
                for order in range(1, orders_per_phase + 1):
                    key = phase if orders_per_phase == 1 else f"{phase}-{order:06d}"
                    reference = len(expected_rows) + 1
                    expected_rows.append((reference, "restore-customer", key, amount, reference, "done", "confirmed"))
            if data_rows != expected_rows or conn.execute("""SELECT (SELECT count(*) FROM orders),
                    (SELECT count(*) FROM work_items), (SELECT count(*) FROM idempotency_results)""").fetchone() != (
                    len(expected_rows), len(expected_rows), len(expected_rows)):
                raise RuntimeError("The restored orders, jobs, or idempotency results differ from the recovery point")
            try:
                with conn.transaction():
                    conn.execute("INSERT INTO orders VALUES (-1,'restore-customer','unexpected',1)")
            except psycopg.errors.ReadOnlySqlTransaction:
                pass
            else:
                raise RuntimeError("Writes became possible before a separate recovery authorization")
        require_refusal(peer, sslcert="", sslkey="")
        require_refusal(peer, sslmode="disable")
        verified_at = datetime.now(UTC)
        if archive_tools:
            verifier, verifier_dsn, stop_verifier = restore_copy("audit-verifier", "promote", _RESTORE_ROLE)
            await_read(verifier_dsn, verifier, "SELECT pg_is_in_recovery(), system_identifier FROM pg_control_system()",
                       (False, original_identity))
            retained["audit_recovery"] = compare_recovered_audit(root, verifier_dsn, root / "source", audit, archive_tools,
                                                                env, paired_program)
            if stop_verifier() != 0:
                raise RuntimeError("Owned audit verifier PostgreSQL did not stop cleanly")
            await_read(peer, target, "SELECT pg_is_in_recovery(),pg_get_wal_replay_pause_state()", (True, "paused"))
        if stop_target() != 0:
            raise RuntimeError("Owned restore PostgreSQL did not stop cleanly")
        return {
            "point_proof_sha256": sha256(json.dumps({"record": fingerprint, "lsn": location, "wal": catalog[segment]},
                                                  sort_keys=True).encode()).hexdigest(),
            "archive_catalog_sha256": digest(catalog_path), "base_manifest_sha256": digest(base / "backup_manifest"),
            "archived_files": len(catalog), "recovered_rows": len(data_rows), "source_rows": source_rows,
            "synthetic_orders_per_phase": orders_per_phase,
            "pg_verifybackup_passed": True, "source_offline": True, "paused_read_only": True,
            "bad_wal_refused": True, "plaintext_and_missing_certificate_refused": True,
            "recovered_through": recovered_through.isoformat(), "source_required_through_at": source_required_through_at.isoformat(),
            "verified_at": verified_at.isoformat(),
            "restore_to_paused_seconds": ready_seconds, "production_qualification_issued": False,
            **({"retained_backup": retained} if retained else {}),
        }


def retained_report_registration(path):
    from sova.adapters.kubernetes.https import private_text
    from sova.domain.contracts import digest as contract_digest, identifier
    from sova.domain.json_documents import json_document
    from sova.domain.migration_program import check_program_run

    raw = json_document(private_text(path, limit=8192), 8192)
    if type(raw) is not dict or set(raw) != {"program_sha256", "contract_sha256", "run", "environment_id", "archive_profile_sha256"}:
        raise ValueError("Exact independent retained restore context required")
    for key in ("program_sha256", "contract_sha256", "archive_profile_sha256"):
        contract_digest(raw[key])
    identifier(raw["environment_id"])
    check_program_run(raw["run"])
    return raw


def retained_report(result, registration):
    from sova.domain.retained_restore import METHOD

    archived = result["retained_backup"]
    if archived["archive_profile_sha256"] != registration["archive_profile_sha256"]:
        raise ValueError("The recovery archive measured in this trial is outside the registered program profile")
    fact = {key: result[key] for key in ("recovered_rows", "recovered_through", "source_required_through_at", "verified_at", "source_offline")}
    fact.update({key: archived[key] for key in ("retain_until", "restore_started_at", "backup_version_sha256", "archive_profile_sha256")})
    fact.update(method=METHOD, environment_id=registration["environment_id"],
                excluded_later_rows=result["source_rows"] - result["recovered_rows"],
                archive_version_confirmed=archived["retrieved_base_verified"], altered_wal_refused=result["bad_wal_refused"],
                unrelated_key_refused=archived["unrelated_key_denied"], restored_read_only=result["paused_read_only"])
    return {"version": 1, "measurement": fact,
            **{key: registration[key] for key in ("program_sha256", "contract_sha256", "run")}}


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "archive":
        vault, source = map(Path, sys.argv[2:4])
        publish_wal(source, vault, sys.argv[4])
        return 0
    if len(sys.argv) == 6 and sys.argv[1] == "restore":
        return 0 if load_wal(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], Path(sys.argv[5])) else 1
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-bin", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    for name in _TOOLS:
        parser.add_argument("--" + name.replace("_", "-") + "-sha256", required=True)
    parser.add_argument("--age-bin", type=Path)
    parser.add_argument("--age-sha256")
    parser.add_argument("--age-keygen-sha256")
    parser.add_argument("--archive-restart-checkpoint", type=Path)
    parser.add_argument("--archive-bucket")
    parser.add_argument("--orders-per-phase", type=int, default=1, help="Bounded synthetic orders before and after the restore point")
    parser.add_argument("--retained-report-context", type=Path)
    parser.add_argument("--paired-program-archive-profile-sha256",
                        help="Verify both recovery and audit in one local program against the pinned owned archive profile")
    args = parser.parse_args()
    if not 1 <= args.orders_per_phase <= 20_000:
        parser.error("The synthetic workload requires 1 to 20,000 orders per phase")
    os.umask(0o077)
    pg, out = args.postgres_bin.resolve(strict=True), args.artifacts.resolve()
    tool_pins = {name: getattr(args, name + "_sha256") for name in _TOOLS}
    if any(digest(pg / name) != expected for name, expected in tool_pins.items()):
        parser.error("The native PostgreSQL toolchain does not match its pinned binaries")
    env = {"PATH": str(pg) + os.pathsep + "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC",
           "HOME": os.environ["HOME"], "PYTHONPATH": str(_REPO / "src") + os.pathsep + str(_REPO / "tests")}
    out.mkdir(mode=0o700, exist_ok=False)
    paths = [_REPO / name for name in ("tests/qualification_native_pitr.py", "tests/qualification_postgres.py",
                                       "tests/qualification_source_integrity.py", "src/sova/qualification/order_schema.py")]
    archive_tools = None
    restart = args.archive_restart_checkpoint
    if restart and (not args.age_bin or not restart.is_absolute() or not restart.is_dir()
                    or restart.is_symlink() or restart.stat().st_mode & 0o077):
        parser.error("Use an owned absolute restart checkpoint directory for a retained store trial")
    if args.archive_bucket and (not args.age_bin or not re.fullmatch(r"sova-pitr-[0-9a-f]{20}", args.archive_bucket)):
        parser.error("The owned trial bucket must match sova-pitr- followed by 20 lowercase hexadecimal digits")
    if args.retained_report_context and not args.archive_bucket:
        parser.error("Producing an enrolled restore report requires a registered owned trial bucket")
    paired_program = None
    if args.paired_program_archive_profile_sha256:
        if (not args.archive_bucket or args.retained_report_context
                or not re.fullmatch(r"[0-9a-f]{64}", args.paired_program_archive_profile_sha256)):
            parser.error("Paired program verification requires one owned archive bucket and its SHA-256 profile")
        from qualification_pitr_program import RecoveryProgram

        paired_program = RecoveryProgram(out, args.paired_program_archive_profile_sha256)
        paths.extend(_REPO / name for name in ("tests/qualification_pitr_program.py", "tests/qualification_native_postgres.py",
            "src/sova/qualification/__main__.py", "src/sova/qualification/audit_continuity.py",
            "src/sova/domain/audit_continuity.py", "src/sova/domain/migration_program.py", "src/sova/service/program_observation.py"))
    retained_context = retained_report_registration(args.retained_report_context) if args.retained_report_context else None
    if any((args.age_bin, args.age_sha256, args.age_keygen_sha256)):
        if not all((args.age_bin, args.age_sha256, args.age_keygen_sha256)):
            parser.error("Supply the exact age and age-keygen binaries for the retained store trial")
        archive_tools = tuple(args.age_bin.resolve(strict=True) / name for name in ("age", "age-keygen"))
        for binary, pinned in zip(archive_tools, (args.age_sha256, args.age_keygen_sha256), strict=True):
            if digest(binary) != pinned:
                parser.error("The age toolchain does not match its pinned binaries")
            tool_pins[binary.name] = pinned
        paths.extend(_REPO / name for name in ("tests/qualification_retained_pitr.py",
            "src/sova/adapters/s3_recovery_archive.py", "src/sova/interfaces/recovery_archive.py",
            "src/sova/interfaces/cli.py", "src/sova/domain/retained_restore.py",
            "src/sova/interfaces/lifecycle_audit.py", "src/sova/service/schema.py",
            "src/sova/adapters/sql/postgres_lifecycle_audit_export_v1.sql"))
    source = record_sources(_REPO, paths)
    if source["source_checkout_mismatches"]:
        raise ValueError("Use an immutable committed checkout for recovery verification")

    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, interrupt)
    with TemporaryDirectory(prefix="sova-pitr-", dir="/tmp") as temp:
        result = run_owned(Path(temp), out, pg, env, archive_tools, restart, archive_bucket=args.archive_bucket,
                           paired_program=paired_program, orders_per_phase=args.orders_per_phase)
    if changed_sources(_REPO, source["sources_sha256"], source["source_links_sha256"]):
        raise ValueError("Recovery verification sources changed during the run")
    report = source | result | {"passed": True, "tools_sha256": tool_pins, "owned_data_removed": not Path(temp).exists(),
                                "observed_at": datetime.now(UTC).isoformat()}
    if retained_context:
        if not report["owned_data_removed"]:
            raise ValueError("The owned recovery resources must be cleaned up before publishing a report")
        with (out / "retained-restore-report.json").open("x") as output:
            json.dump(retained_report(result, retained_context), output, sort_keys=True)
    if paired_program is not None:
        if not report["owned_data_removed"]:
            raise ValueError("The owned restore data must be removed before the paired proof is submitted")
        registration = paired_program.binding | {"contract_sha256": paired_program.contract.fingerprint,
            "environment_id": paired_program.program.target_scope.environment_id,
            "archive_profile_sha256": paired_program.archive_profile_sha256}
        paired_program.seal_restore(retained_report(result, registration))
        report["paired_program"] = paired_program.verify(pg, env, orders_per_phase=args.orders_per_phase)
        if not report["paired_program"]["control_database_removed"]:
            raise ValueError("Paired verification control data cleanup is unconfirmed")
    with (out / "run.json").open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(json.dumps({"passed": report["passed"], "recovered_rows": result["recovered_rows"],
                      "restore_to_paused_seconds": result["restore_to_paused_seconds"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
