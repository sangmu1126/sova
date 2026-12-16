import base64
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from sova.adapters.kubernetes.handoff_controls import KubernetesHandoffControls
from sova.adapters.secrets_handoff import AwsSecretsManagerSource, SecretsToKubernetes
from sova.domain.contracts import ContractError, EffectCommand, EffectStatus, ResourceScope


NOW = datetime(2026, 12, 16, tzinfo=UTC)
ORIGINAL = b"synthetic-private-input-one"
REPLACED = b"synthetic-private-input-two"


def secret(version="1", uid="original", value=ORIGINAL):
    return {"metadata": {"uid": uid, "resourceVersion": version},
            "data": {"credentials": base64.b64encode(value).decode()}}


def adapter(sources, targets):
    source = Mock()
    source.current.side_effect = sources
    controls = Mock(spec=KubernetesHandoffControls)
    controls.secret.side_effect = targets
    configured = SecretsToKubernetes("secrets-handoff", source=source, controls=controls,
                                     mappings={"orders/source": ("orders-db", "credentials")})
    command = EffectCommand(ResourceScope("t", "orders", "target", "secrets"), "op", "copy",
                            configured.adapter_id, "copy_secrets", "op-copy", "a" * 64, "release", 1,
                            NOW + timedelta(minutes=1), "{}")
    return configured, command


@pytest.mark.parametrize(("later_version", "later_value", "later_target"), [
    ("2", ORIGINAL, secret()),  # Rotation can change identity without changing bytes.
    ("2", REPLACED, secret()),
    ("1", ORIGINAL, secret(version="2")),
    ("1", ORIGINAL, secret(uid="replacement")),
    ("1", ORIGINAL, secret(value=REPLACED)),
])
def test_rotation_or_destination_change_during_the_comparison_cannot_pass(later_version, later_value, later_target):
    verifier, command = adapter([("1", ORIGINAL), (later_version, later_value)], [secret(), later_target])
    result = verifier.readback(command, NOW)
    assert result.status == EffectStatus.UNKNOWN and result.evidence["secrets"][0]["matches"] is False
    for value in (ORIGINAL, REPLACED):
        assert value.decode() not in result.evidence_json and base64.b64encode(value).decode() not in result.evidence_json


def test_matching_current_versions_pass_and_patch_uses_the_observed_identity():
    verifier, command = adapter([("1", ORIGINAL)] * 3, [secret()] * 3)
    verifier.apply(command)
    verifier.controls.set_secret_value.assert_called_once_with(
        "orders-db", "1", "credentials", base64.b64encode(ORIGINAL).decode(), object_uid="original",
    )
    assert verifier.readback(command, NOW).status == EffectStatus.APPLIED


@pytest.mark.parametrize("mutation", [{"Name": "another-secret"}, {"VersionStages": ["AWSPREVIOUS"]},
                                       {"VersionId": "invalid"}, {"SecretBinary": REPLACED}])
def test_aws_requires_the_enrolled_name_and_current_version_without_disclosing_values(mutation):
    reply = {"Name": "orders/source", "VersionId": "a" * 32, "VersionStages": ["AWSCURRENT"],
             "SecretString": ORIGINAL.decode()}
    client = Mock()
    client.get_secret_value.return_value = reply
    reader = AwsSecretsManagerSource(client)
    assert reader.current("orders/source") == ("a" * 32, ORIGINAL)
    client.get_secret_value.return_value = reply | mutation
    with pytest.raises(ContractError) as error:
        reader.current("orders/source")
    assert ORIGINAL.decode() not in str(error.value) and REPLACED.decode() not in str(error.value)


def test_full_arn_prevents_a_same_name_resource_from_replacing_the_enrolled_secret():
    arn = "arn:aws:secretsmanager:ap-northeast-2:123456789012:secret:orders/source-yTJs61"
    client = Mock()
    registered = {"Name": "orders/source", "ARN": arn, "VersionId": "c" * 32,
                  "VersionStages": ["AWSCURRENT"], "SecretBinary": ORIGINAL}
    client.get_secret_value.return_value = registered
    reader = AwsSecretsManagerSource(client)
    assert reader.current(arn) == ("c" * 32, ORIGINAL)
    client.get_secret_value.assert_called_once_with(SecretId=arn, VersionStage="AWSCURRENT")

    client.get_secret_value.return_value = registered | {"ARN": arn.replace("yTJs61", "aaaaaa")}
    with pytest.raises(ContractError, match="differs"):
        reader.current(arn)
    with pytest.raises(ContractError, match="complete Secrets Manager ARN"):
        reader.current(arn.removesuffix("-yTJs61"))
    assert client.get_secret_value.call_count == 2
