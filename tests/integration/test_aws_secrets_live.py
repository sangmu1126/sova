"""AWS Secrets Manager (the cloud_secrets secret store) to Kubernetes Secrets (on premises).

Run-scoped secrets with random values in the real AWS account move into
pre-created Secrets on a disposable kind cluster. The adapter's token may only
get and patch those Secrets. Values are compared in the test and never
printed; evidence must not contain them in any form.
"""

from datetime import UTC, datetime, timedelta
import json
import secrets

from aws_fixtures import assert_no_value_in, stored_secret
from kind_support import kubectl
import pytest

from sova.adapters.kubernetes.https import KubernetesRequestRefused
from sova.adapters.secrets_handoff import SecretsManagerToKubernetes
from sova.domain.contracts import ContractError, EffectCommand, EffectStatus, ResourceScope

pytestmark = [pytest.mark.aws_live, pytest.mark.kubernetes]


def adapter(cloud_secrets, kind_secrets):
    return SecretsManagerToKubernetes(
        "secrets-handoff", secretsmanager=cloud_secrets["sm"], controls=kind_secrets["controls"](),
        mappings={cloud_secrets["names"]["db"]: ("orders-db", "credentials"),
                  cloud_secrets["names"]["api"]: ("orders-api", "api-key")})


def command(a):
    return EffectCommand(
        ResourceScope("tenant-orders", "orders", "kind_secrets-target", "unit-secrets"), "op-secrets",
        "copy", a.adapter_id, "copy_secrets", "op-secrets:copy", "a" * 64, "revision-1", 1,
        datetime.now(UTC) + timedelta(minutes=10), "{}")


def readback(a):
    return a.readback(command(a), datetime.now(UTC))


def test_secrets_move_and_no_value_ever_appears_in_evidence(cloud_secrets, kind_secrets):
    a = adapter(cloud_secrets, kind_secrets)
    before = readback(a)
    assert before.status == EffectStatus.UNKNOWN  # nothing copied yet
    a.validate(command(a))
    a.apply(command(a))
    after = readback(a)
    assert after.status == EffectStatus.APPLIED, after.evidence
    assert stored_secret(kind_secrets, "orders-db", "credentials") == cloud_secrets["values"]["db"]
    assert stored_secret(kind_secrets, "orders-api", "api-key") == cloud_secrets["values"]["api"]
    for observation in (before, after):
        assert_no_value_in(observation.evidence_json, cloud_secrets["values"].values())
    assert {s["target"] for s in after.evidence["secrets"]} == {
        "orders-db/credentials", "orders-api/api-key"}
    a.apply(command(a))  # idempotent
    assert readback(a).status == EffectStatus.APPLIED


def test_a_rotation_at_the_source_makes_the_copy_stale_until_copied_again(cloud_secrets, kind_secrets):
    a = adapter(cloud_secrets, kind_secrets)
    a.apply(command(a))
    rotated = json.dumps({"username": "orders", "password": secrets.token_urlsafe(24)})
    cloud_secrets["sm"].put_secret_value(SecretId=cloud_secrets["names"]["db"], SecretString=rotated)
    stale = readback(a)
    assert stale.status == EffectStatus.UNKNOWN
    assert {s["target"]: s["matches"] for s in stale.evidence["secrets"]} == {
        "orders-db/credentials": False, "orders-api/api-key": True}
    a.apply(command(a))
    assert readback(a).status == EffectStatus.APPLIED
    assert stored_secret(kind_secrets, "orders-db", "credentials") == rotated.encode()
    assert_no_value_in(stale.evidence_json, [rotated.encode(), *cloud_secrets["values"].values()])


def test_rotation_during_readback_and_recreated_target_fail_closed(cloud_secrets, kind_secrets, monkeypatch):
    verifier = adapter(cloud_secrets, kind_secrets)
    verifier.apply(command(verifier))
    original_read = verifier.source.current
    db = cloud_secrets["names"]["db"]
    db_reads = 0

    def rotate_between_reads(secret_id):
        nonlocal db_reads
        if secret_id == db:
            db_reads += 1
            if db_reads == 2:
                cloud_secrets["sm"].put_secret_value(SecretId=db, SecretString=cloud_secrets["values"]["db"].decode())
        return original_read(secret_id)

    monkeypatch.setattr(verifier.source, "current", rotate_between_reads)
    observed = readback(verifier)
    assert db_reads == 2 and observed.status == EffectStatus.UNKNOWN
    assert_no_value_in(observed.evidence_json, cloud_secrets["values"].values())
    assert readback(verifier).status == EffectStatus.APPLIED

    old = verifier.controls.secret("orders-db")["metadata"]
    context, namespace = kind_secrets["context"], kind_secrets["namespace"]
    kubectl(context, "-n", namespace, "delete", "secret", "orders-db", "--timeout=30s")
    kubectl(context, "-n", namespace, "create", "secret", "generic", "orders-db")
    new = verifier.controls.secret("orders-db")["metadata"]
    assert old["uid"] != new["uid"]
    with pytest.raises(KubernetesRequestRefused) as refused:
        verifier.controls.set_secret_value("orders-db", new["resourceVersion"], "credentials", "eA==",
                                           object_uid=old["uid"])
    assert refused.value.status in (409, 422)
    assert stored_secret(kind_secrets, "orders-db", "credentials") is None
    verifier.apply(command(verifier))
    assert readback(verifier).status == EffectStatus.APPLIED


def test_access_is_limited_to_the_registered_secrets_and_errors_say_nothing(cloud_secrets, kind_secrets):
    with pytest.raises(KubernetesRequestRefused) as refused:
        kind_secrets["controls"]().secret("unrelated")  # same namespace, not granted
    assert refused.value.status == 403
    missing = SecretsManagerToKubernetes(
        "secrets-handoff", secretsmanager=cloud_secrets["sm"], controls=kind_secrets["controls"](),
        mappings={f"{cloud_secrets['names']['db']}-missing": ("orders-db", "credentials")})
    with pytest.raises(ContractError) as error:
        missing.apply(command(missing))
    assert str(error.value) == f"Source secret unavailable: {cloud_secrets['names']['db']}-missing"
    assert error.value.__cause__ is None and error.value.__suppress_context__
