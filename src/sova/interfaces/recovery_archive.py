"""Publish or recover one encrypted file through a registered retention store."""

from contextlib import ExitStack, closing
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.adapters.otel_collector import _require_backend
from sova.adapters.private_https import checked_private_address
from sova.adapters.s3_recovery_archive import RetainedRecoveryObject, S3RecoveryArchive
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document


_COMMON = {"version", "tenant_id", "application_id", "environment_id", "object_id", "sealed_sha256", "retain_until", "store"}
_STORE = {"kind", "bucket", "region"}
_SPECIFIC = {"aws": {"account_id", "reader_role_id", "writer_role_id"},
             "s3-compatible": {"origin", "ca_sha256", "reader_key_id_sha256", "writer_key_id_sha256"}}
_RECEIPT = {"key", "version", "sealed_sha256", "sealed_bytes", "retained_until"}


def _pinned(path, pin):
    raw = private_text(path, limit=16384)
    if sha256(raw.encode()).hexdigest() != digest(pin):
        raise ContractError("Recovery record differs from its registered digest")
    return json_document(raw, 16384)


def _match(value, pattern):
    if type(value) is not str or len(value) > 256 or not re.fullmatch(pattern, value):
        raise ContractError("Invalid registered recovery scope or identity")
    return value


def _time(value):
    if type(value) is not str or len(value) > 40:
        raise ContractError("A finite recovery retention instant is required")
    return utc(datetime.fromisoformat(value))


def _registration(path, pin):
    document = _pinned(path, pin)
    if type(document) is not dict or set(document) != _COMMON or type(document["version"]) is not int or document["version"] != 1:
        raise ContractError("Exact registered recovery archive required")
    store = document["store"]
    kind = store.get("kind") if type(store) is dict else None
    if type(kind) is not str or kind not in _SPECIFIC or set(store) != _STORE | _SPECIFIC[kind]:
        raise ContractError("Unknown recovery store registration")
    for key in ("tenant_id", "application_id", "environment_id"):
        _match(document[key], r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
    _match(document["object_id"], r"[0-9a-f]{32}")
    _match(store["bucket"], r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
    _match(store["region"], r"[a-z]{2}(?:-[a-z][a-z0-9]*)+-[1-9][0-9]*")
    digest(document["sealed_sha256"])
    until = _time(document["retain_until"])
    if until.microsecond:
        raise ContractError("Specify the recovery retention date to whole seconds")
    if kind == "aws":
        _match(store["account_id"], r"[0-9]{12}")
        identities = tuple(_match(store[name + "_role_id"], r"AROA[A-Z0-9]{16,30}") for name in ("reader", "writer"))
    else:
        endpoint = _require_backend(store["origin"])
        if endpoint.path:
            raise ContractError("Registered private store requires an HTTPS origin")
        if endpoint.hostname == "localhost":
            raise ContractError("Register the private IP with its TLS certificate identity")
        checked_private_address(endpoint.hostname, None)
        digest(store["ca_sha256"])
        identities = tuple(digest(store[name + "_key_id_sha256"]) for name in ("reader", "writer"))
    if identities[0] == identities[1]:
        raise ContractError("Recovery read and publication require separate identities")
    return document, until


def _archive_profile_sha256(registration):
    scope = {name: registration[name] for name in ("tenant_id", "application_id", "environment_id", "store")}
    profile = {"format": "retained-s3-archive-v1", **scope}
    return sha256(canonical_json(profile, limit=16384).encode()).hexdigest()


def describe_archive(path, pin):
    registration, _ = _registration(path, pin)
    return {"archive_profile_sha256": _archive_profile_sha256(registration), "authorizes_execution": False}


def _compatible_credential(path, expected):
    private = json_document(private_text(path, limit=8192), 8192)
    if type(private) is not dict or set(private) != {"access_key_id", "secret_access_key"}:
        raise ContractError("Exact private recovery credential required")
    key = _match(private["access_key_id"], r"[!-~]{3,128}")
    secret = _match(private["secret_access_key"], r"[!-~]{12,256}")
    if sha256(key.encode()).hexdigest() != expected:
        raise ContractError("Recovery credential does not match its registered identity")
    return {"aws_access_key_id": key, "aws_secret_access_key": secret}


def _open_archive(stack, registration, args, *, publish):
    from boto3 import Session
    from botocore.config import Config

    spec = registration["store"]
    limits = Config(connect_timeout=4, read_timeout=15, retries={"total_max_attempts": 1, "mode": "standard"},
                    ignore_configured_endpoint_urls=True, proxies={}, s3={"addressing_style": "path"})
    trust, owner = True, None
    if spec["kind"] == "aws":
        if args.ca_file or args.reader_credential_file or getattr(args, "writer_credential_file", None):
            raise ContractError("AWS retention requires explicitly registered role profiles")
        owner = spec["account_id"]
        origin = f"https://s3.{spec['region']}.amazonaws.com"

        def session(role):
            profile = _match(getattr(args, role + "_profile"), r"[A-Za-z0-9_.@+-]{1,128}")
            active = Session(profile_name=profile, region_name=spec["region"])
            with closing(active.client("sts", config=limits)) as sts:
                identity = sts.get_caller_identity()
            arn = identity.get("Arn", "")
            user = identity.get("UserId", "").split(":", 1)[0]
            if (identity.get("Account") != owner or not arn.startswith(f"arn:aws:sts::{owner}:assumed-role/")
                    or user != spec[role + "_role_id"]):
                raise ContractError("Current AWS role differs from the registered recovery identity")
            return active, {}
    else:
        if args.reader_profile or getattr(args, "writer_profile", None) or not args.ca_file:
            raise ContractError("A private CA and separately scoped recovery credentials are required")
        origin = spec["origin"]
        ca = private_text(args.ca_file, limit=65536)
        if sha256(ca.encode()).hexdigest() != spec["ca_sha256"]:
            raise ContractError("Recovery CA differs from its registered digest")
        bundle = stack.enter_context(NamedTemporaryFile(prefix="sova-recovery-ca-"))
        bundle.write(ca.encode())
        bundle.flush()
        trust = bundle.name

        def session(role):
            credential = getattr(args, role + "_credential_file")
            if credential is None:
                raise ContractError("Private recovery credential file required")
            keys = _compatible_credential(credential, spec[role + "_key_id_sha256"])
            return Session(), keys

    registered = urlsplit(origin)

    def require_destination(request, **_):
        destination = urlsplit(request.url)
        bucket_path = "/" + spec["bucket"]
        if ((destination.scheme, destination.hostname, destination.port or 443)
                != (registered.scheme, registered.hostname, registered.port or 443)
                or (destination.path != bucket_path and not destination.path.startswith(bucket_path + "/"))):
            raise ContractError("Recovery request was redirected outside its registered store")

    def open_client(role):
        binding, keys = session(role)
        client = stack.enter_context(closing(binding.client("s3", endpoint_url=origin, region_name=spec["region"],
                                                          config=limits, verify=trust, **keys)))
        client.meta.events.register("before-send.s3.*", require_destination)
        return client

    return S3RecoveryArchive(open_client("reader"), spec["bucket"], writer=open_client("writer") if publish else None,
                             tenant=registration["tenant_id"], application=registration["application_id"],
                             environment=registration["environment_id"], expected_owner=owner)


def run_archive(args, *, publish):
    registration, until = _registration(args.registration, args.registration_sha256)
    object_id = registration["object_id"]
    pin = registration["sealed_sha256"]
    if not publish:
        supplied = _pinned(args.receipt, args.receipt_sha256)
        if (type(supplied) is not dict or set(supplied) != {"registration_sha256", "retained"}
                or supplied["registration_sha256"] != args.registration_sha256
                or type(supplied["retained"]) is not dict or set(supplied["retained"]) != _RECEIPT):
            raise ContractError("Recovery receipt differs from its registered archive")
        fields = supplied["retained"]
        retained = RetainedRecoveryObject(**(fields | {"retained_until": _time(fields["retained_until"])}))
        if retained.sealed_sha256 != pin or retained.retained_until != until:
            raise ContractError("Recovery receipt does not match the approved hash and retention")
    with ExitStack() as stack:
        archive = _open_archive(stack, registration, args, publish=publish)
        if publish:
            with new_owned_output(args.output, label="Retained receipt") as target:
                retained = archive.publish(object_id, args.sealed, sha256_pin=pin, retain_until=until)
                private = {"registration_sha256": args.registration_sha256,
                           "retained": asdict(retained) | {"retained_until": until.isoformat()}}
                target.write((canonical_json(private, limit=16384) + "\n").encode())
        else:
            archive.restore(object_id, retained, args.output)
    return {"state": "retained" if publish else "recovered", "sealed_sha256": pin,
            "archive_profile_sha256": _archive_profile_sha256(registration),
            "sealed_bytes": retained.sealed_bytes, "authorizes_execution": False}
