"""Exchange the owned native PITR fixture through a separate HTTPS object store."""

from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
from io import StringIO
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectionClosedError

from sova.adapters.s3_recovery_archive import S3RecoveryArchive
from sova.domain.contracts import ContractError

DEFAULT_ARCHIVE_SCOPE = {"tenant_id": "sova-drill", "application_id": "orders", "environment_id": "source-local"}
_MEMBERS = ("base", "wal-archive", "wal-catalog.json")
_MAX_UNPACKED = 256 * 1024**2


def _pin(path):
    with path.open("rb") as content:
        return file_digest(content, "sha256").hexdigest()


def _clients():
    endpoint = os.environ["SOVA_TEST_S3_ENDPOINTS"]
    url = urlsplit(endpoint)
    ca = Path(os.environ["SOVA_TEST_S3_CA_FILE"])
    if (url.scheme != "https" or url.hostname not in {"127.0.0.1", "localhost"} or not url.port
            or url.username is not None or url.password is not None or url.path or url.query or url.fragment
            or not ca.is_absolute() or not ca.is_file()):
        raise ValueError("The recovery qualification uses one owned HTTPS loopback store and a trusted CA")
    peers = [os.environ["SOVA_TEST_S3_ROOT"], *os.environ["SOVA_TEST_S3_WRITERS"].split(",")]
    keys = [peer.split(":", 1) for peer in peers]
    if len(keys) != 3 or any(len(key) != 2 or not all(key) for key in keys):
        raise ValueError("Separate fixture administrator, backup writer and recovery reader required")
    if len({key[0] for key in keys}) != 3 or len({key[1] for key in keys}) != 3:
        raise ValueError("Backup and recovery credentials must come from separate fixture identities")
    options = Config(s3={"addressing_style": "path"}, ignore_configured_endpoint_urls=True, proxies={},
                     retries={"total_max_attempts": 1}, connect_timeout=4, read_timeout=15)
    return [(access, boto3.client("s3", region_name="us-east-1", endpoint_url=endpoint,
                                 verify=str(ca), aws_access_key_id=access, aws_secret_access_key=secret,
                                 config=options)) for access, secret in keys]


def _denied(call, expected="AccessDenied"):
    try:
        call()
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == expected:
            return
        raise
    raise RuntimeError("An action outside the registered backup policy succeeded")


def _extract(bundle, root):
    with tarfile.open(bundle, "r:gz") as archive:
        members, names, total = [], set(), 0
        for row in archive:
            name = PurePosixPath(row.name)
            if (not name.parts or name.as_posix() != row.name or name.parts[0] not in _MEMBERS or ".." in name.parts
                    or not (row.isdir() or row.isreg()) or row.name in names or len(names) >= 4096):
                raise ValueError("Unexpected legacy, linked or unbounded PITR archive entry")
            total += row.size
            if total > _MAX_UNPACKED:
                raise ValueError("The restored backup exceeds the fixture data bound")
            members.append(row)
            names.add(row.name)
        if not set(_MEMBERS).issubset(names):
            raise ValueError("The backup does not contain the base, WAL and catalogue")
        archive.extractall(root, members=members, filter="data")


def _restart_checkpoint(directory):
    (directory / "store-restart-requested").touch(mode=0o600, exist_ok=False)
    deadline = monotonic() + 60
    while monotonic() < deadline:
        if (directory / "store-restarted").is_file():
            return
        sleep(.2)
    raise RuntimeError("Owned store restart was not independently confirmed")


class LostPublicationResponse:
    def __init__(self, writer):
        self.writer = writer
        self.completed = 0

    def put_object(self, **arguments):
        self.writer.put_object(**arguments)
        self.completed += 1
        raise ConnectionClosedError(endpoint_url="owned recovery store")


def _registration(scope, bucket, writer, reader, *, ca, pin, until):
    return {"version": 1, **scope, "object_id": uuid4().hex, "sealed_sha256": pin,
                    "retain_until": until.isoformat(), "store": {
                        "kind": "s3-compatible", "bucket": bucket, "region": "us-east-1", "ca_sha256": _pin(ca),
                        "origin": os.environ["SOVA_TEST_S3_ENDPOINTS"].replace("https://localhost:", "https://127.0.0.1:"),
                        "reader_key_id_sha256": sha256(reader.encode()).hexdigest(),
                        "writer_key_id_sha256": sha256(writer.encode()).hexdigest(),
                    }}


def archive_profile(scope, bucket, directory):
    from sova.interfaces.recovery_archive import describe_archive
    from qualification_private_files import private_file

    _, writer, reader = (raw.split(":", 1)[0] for raw in (
        os.environ["SOVA_TEST_S3_ROOT"], *os.environ["SOVA_TEST_S3_WRITERS"].split(",")))
    registration = _registration(scope, bucket, writer, reader, ca=Path(os.environ["SOVA_TEST_S3_CA_FILE"]),
                                 pin="0" * 64, until=datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2))
    path = private_file(directory / "planned-archive.json", json.dumps(registration))
    return describe_archive(path, _pin(path))["archive_profile_sha256"]


def _operator_archive(root, scope, bucket, writer, reader, *, sealed, pin, until):
    from sova.interfaces.cli import main as cli

    ca = root / "operator-store-ca.pem"
    ca.write_bytes(Path(os.environ["SOVA_TEST_S3_CA_FILE"]).read_bytes())
    ca.chmod(0o600)
    registration = _registration(scope, bucket, writer, reader, ca=ca, pin=pin, until=until)
    registration_file = root / "operator-store-registration.json"
    registration_file.write_text(json.dumps(registration))
    registration_file.chmod(0o600)
    credentials = {}
    for raw in os.environ["SOVA_TEST_S3_WRITERS"].split(","):
        access, secret = raw.split(":", 1)
        path = root / ("operator-reader.json" if access == reader else "operator-writer.json")
        path.write_text(json.dumps({"access_key_id": access, "secret_access_key": secret}))
        path.chmod(0o600)
        credentials[access] = path
    common = ["--registration", str(registration_file), "--registration-sha256", _pin(registration_file), "--ca-file", str(ca)]
    receipt = root / "operator-receipt.json"
    publish = ["publish-sealed-recovery", *common, "--sealed", str(sealed), "--output", str(receipt),
               "--writer-credential-file", str(credentials[writer])]
    if cli(publish + ["--reader-credential-file", str(credentials[writer])]) != 2 or receipt.exists():
        raise RuntimeError("Wrong read identity was admitted to locked publication")
    common += ["--reader-credential-file", str(credentials[reader])]
    if cli(publish + ["--reader-credential-file", str(credentials[reader])]) != 0:
        raise RuntimeError("Registered operator could not publish the retained version")
    recovered = root / "operator-restore.age"

    def recover():
        command = ["recover-sealed-version", *common, "--output", str(recovered), "--receipt", str(receipt)]
        if cli(command + ["--receipt-sha256", "0" * 64]) != 2 or recovered.exists():
            raise RuntimeError("Wrong receipt digest left a recovered file behind")
        reply = StringIO()
        with redirect_stdout(reply):
            outcome = cli(command + ["--receipt-sha256", _pin(receipt)])
        if outcome != 0 or _pin(recovered) != pin:
            raise RuntimeError("Operator could not read the exact retained encrypted version")
        for path in credentials.values():
            path.unlink()
        return recovered, json.loads(reply.getvalue())["archive_profile_sha256"]

    return recover


def exchange(root, age, keygen, env, out, restart=None, audit=None, registered_bucket=None, scope=None):
    """Remove every local backup input, then recover only the locked S3 version."""
    (owner, admin), (publisher, writer), (recovery, reader) = _clients()
    bucket = registered_bucket or "sova-pitr-" + uuid4().hex[:20]
    scope = DEFAULT_ARCHIVE_SCOPE if scope is None else scope
    selection = {"tenant": scope["tenant_id"], "application": scope["application_id"],
                 "environment": scope["environment_id"]}
    readback = S3RecoveryArchive(reader, bucket, **selection)
    try:
        admin.head_bucket(Bucket=bucket)
    except ClientError as error:
        if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 404:
            raise
    else:
        raise RuntimeError("A recovery drill requires a fresh bucket on the owned fixture store")
    admin.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    resource = f"arn:aws:s3:::{bucket}/{readback.prefix}*"
    permission = ((publisher, ["s3:PutObject", "s3:PutObjectRetention"]),
                  (recovery, ["s3:GetObjectVersion", "s3:GetObjectRetention"]))
    admin.put_bucket_policy(Bucket=bucket, Policy=json.dumps({
        "Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Principal": {"AWS": access}, "Action": actions, "Resource": resource}
            for access, actions in permission] + [{
                "Effect": "Allow", "Principal": {"AWS": recovery}, "Action": ["s3:ListBucketVersions"],
                "Resource": f"arn:aws:s3:::{bucket}", "Condition": {"StringLike": {"s3:prefix": f"{readback.prefix}*"}},
            }]}))
    detach = LostPublicationResponse(writer)
    archive = S3RecoveryArchive(reader, bucket, **selection, writer=detach)
    identifier = uuid4().hex
    bundle, sealed, recovered_sealed = (root / name for name in ("base.tar.gz", "base.age", "restore.age"))
    recipient, identity, wrong = (root / name for name in ("recipient", "offline-identity", "wrong-identity"))
    with (out / "age.log").open("x") as log:
        def run(*arguments, check=True):
            return subprocess.run([str(value) for value in arguments], stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=log, check=check, env=env, timeout=60)

        run(keygen, "-o", identity)
        run(keygen, "-y", "-o", recipient, identity)
        run(keygen, "-o", wrong)
        with tarfile.open(bundle, "x:gz") as pack:
            for name in _MEMBERS:
                pack.add(root / name, arcname=name)
        run(age, "-R", recipient, "-o", sealed, bundle)
        expected_bundle = _pin(bundle)
        expected_sealed = _pin(sealed)
        until = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
        receipt = archive.publish(identifier, sealed, sha256_pin=expected_sealed, retain_until=until)
        if archive.publish(identifier, sealed, sha256_pin=expected_sealed, retain_until=until) != receipt or detach.completed != 1:
            raise RuntimeError("An uncertain publication or repeat produced another retained version")
        listing = reader.list_object_versions(Bucket=bucket, Prefix=receipt.key)
        if [row["VersionId"] for row in listing.get("Versions", [])] != [receipt.version] or listing.get("DeleteMarkers"):
            raise RuntimeError("Exactly one retained backup version must exist after retry")
        _denied(lambda: reader.list_object_versions(Bucket=bucket, Prefix="unregistered/"))
        _denied(lambda: writer.list_object_versions(Bucket=bucket, Prefix=receipt.key))
        version = {"Bucket": bucket, "Key": receipt.key, "VersionId": receipt.version}
        _denied(lambda: writer.get_object(**version))
        _denied(lambda: reader.delete_object(**version))
        _denied(lambda: admin.delete_object(**version))
        _denied(lambda: admin.put_object_retention(**version, Retention={"Mode": "COMPLIANCE",
                "RetainUntilDate": datetime.now(UTC) + timedelta(minutes=45)}))
        recover_via_command = _operator_archive(root, scope, bucket, publisher, recovery,
                                                sealed=sealed, pin=expected_sealed, until=until)
        if audit is not None:
            audit_store = root / "audit-store"
            audit_store.mkdir(mode=0o700)
            recover_audit = _operator_archive(audit_store, scope, bucket, publisher, recovery, sealed=audit,
                                              pin=_pin(audit), until=until)
            audit.unlink()
        restore_started = datetime.now(UTC)
        shutil.rmtree(root / "data")
        for name in _MEMBERS:
            path = root / name
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        sealed.unlink()
        bundle.unlink()
        if restart:
            _restart_checkpoint(restart)
        _, profile_sha256 = recover_via_command()
        if audit is not None:
            audit_file, audit_profile_sha256 = recover_audit()
            if audit_profile_sha256 != profile_sha256:
                raise RuntimeError("Audit and database backup recoveries used different archive profiles")
            audit_file.rename(audit)

        for backup_id, invalid in ((uuid4().hex, receipt), (identifier, replace(receipt, sealed_sha256="0" * 64)),
                                   (identifier, replace(receipt, retained_until=datetime.now(UTC) - timedelta(seconds=1)))):
            try:
                readback.restore(backup_id, invalid, recovered_sealed)
            except ContractError:
                if recovered_sealed.exists() or any(root.glob(".recovery-*")):
                    raise RuntimeError("Unverified backup content was left available")
            else:
                raise RuntimeError("Wrong scope, checksum or retention admitted recovery")
        readback.restore(identifier, receipt, recovered_sealed)
        if run(age, "-d", "-i", wrong, "-o", root / "unexpected.tar.gz", recovered_sealed, check=False).returncode == 0:
            raise RuntimeError("An unrelated recovery identity decrypted the backup")
        run(age, "-d", "-i", identity, "-o", bundle, recovered_sealed)
        if _pin(bundle) != expected_bundle:
            raise RuntimeError("The decrypted backup differs from the packed base and WAL")
        _extract(bundle, root)
    return {
        "sealed_sha256": receipt.sealed_sha256, "sealed_bytes": receipt.sealed_bytes,
        "archive_profile_sha256": profile_sha256,
        "backup_version_sha256": sha256(json.dumps(
            {"archive": bucket, "key": receipt.key, "version": receipt.version, "sealed": receipt.sealed_sha256},
            sort_keys=True).encode()).hexdigest(),
        "retain_until": receipt.retained_until.isoformat(), "restore_started_at": restore_started.isoformat(),
        "store_tls": True, "retention": "COMPLIANCE", "separate_store_identities": owner != publisher != recovery,
        "delete_retained_version_denied": True, "shorten_retention_denied": True,
        "scope_digest_and_expiry_refused": True, "unrelated_key_denied": True,
        "lost_publication_response_reconciled": True, "single_version_after_repeat": True,
        "publication_inventory_scope_enforced": True,
        "original_data_and_backup_removed_before_readback": True,
        "store_restart_checkpoint_confirmed": restart is not None,
        "operator_cli_verified_retained_version": True,
    }
