"""Secret handoff: a cloud secret store to Kubernetes Secrets (on premises).

The source is any store that answers ``current(secret_id)`` with the current
version and value: AWS Secrets Manager here (``AWSCURRENT``), GCP Secret
Manager in ``gcp_secret_manager``.

Each registered mapping names a source secret and a target Kubernetes Secret
with a data key. The target Secret is created beforehand by the environment's
owner, so the adapter only ever changes values of objects it was given
(least privilege: ``get`` and ``patch`` on those names).

* ``copy_secrets`` reads each source secret's ``AWSCURRENT`` value and writes it
  into the target key with a JSON Patch that tests the Secret's
  UID and ``resourceVersion`` first.
* The readback compares two observations of the current source version and
  destination identity for each matching value. A rotation, replacement, or
  destination change during the observation leaves the status UNKNOWN.

Values exist only in memory during a call. Observations and errors carry the
secret names, the source version IDs and whether each value matches - never
a value, an encoding of it, or a digest of it (a digest of a short secret can
be brute-forced). Provider error messages are not passed on.

Revoking or rotating the credential behind a secret, so that the copy left in
the cloud stops working, is a separate approved step; this adapter does not
claim it: a readable source is still a dependency.
"""

import base64
from hmac import compare_digest
import re

from botocore.exceptions import ClientError

from sova.adapters.evidence_bounds import bounded
from sova.adapters.kubernetes.handoff_controls import KubernetesHandoffControls
from sova.domain.contracts import ContractError, EffectObservation, EffectStatus, canonical_json

ACTIONS = frozenset({"copy_secrets"})
_SOURCE = re.compile(r"[A-Za-z0-9/_+=.@-]{1,512}")
_AWS_SECRET_ARN = re.compile(r"arn:aws(?:-[a-z0-9]+)*:secretsmanager:[a-z0-9-]{3,40}:"
                             r"[0-9]{12}:secret:(?P<name>[A-Za-z0-9/_+=.@-]{1,512})-[A-Za-z0-9]{6}")
MAX_SECRET_BYTES = 65536


def _value(response):
    string, binary = response.get("SecretString"), response.get("SecretBinary")
    try:
        if type(string) is str and binary is None:
            value = string.encode()
        elif type(binary) is bytes and string is None:
            value = binary
        else:
            raise ContractError("Secret without one valid value")
    except UnicodeError:
        raise ContractError("Secret text could not be decoded") from None
    if not 1 <= len(value) <= MAX_SECRET_BYTES:
        raise ContractError("Secret value exceeds the registered byte range")
    return value


def _target_revision(secret):
    metadata = secret.get("metadata")
    if type(metadata) is not dict:
        raise ContractError("Kubernetes Secret metadata unavailable")
    revision = metadata.get("uid"), metadata.get("resourceVersion")
    if any(type(field) is not str or not 1 <= len(field) <= 256 or not field.isprintable() for field in revision):
        raise ContractError("Kubernetes Secret UID and resource version required")
    return revision


def _target_matches(secret, key, value):
    data = secret.get("data")
    encoded = data.get(key) if type(data) is dict else None
    if type(encoded) is not str or len(encoded) > 4 * ((MAX_SECRET_BYTES + 2) // 3):
        return False
    try:
        return compare_digest(base64.b64decode(encoded, validate=True), value)
    except ValueError:
        return False


class AwsSecretsManagerSource:
    def __init__(self, client):
        if not callable(getattr(client, "get_secret_value", None)):
            raise ContractError("Secrets Manager client required")
        self.client = client

    def current(self, secret_id):
        arn = _AWS_SECRET_ARN.fullmatch(secret_id) if type(secret_id) is str else None
        if arn is None and (type(secret_id) is not str or not _SOURCE.fullmatch(secret_id)):
            raise ContractError("A registered secret name or complete Secrets Manager ARN is required")
        try:
            response = self.client.get_secret_value(SecretId=secret_id,
                                                    VersionStage="AWSCURRENT")
        except ClientError:  # the provider's message is not passed on
            raise ContractError(f"Source secret unavailable: {secret_id}") from None
        version, stages = response.get("VersionId"), response.get("VersionStages")
        name = secret_id if arn is None else arn["name"]
        if (response.get("Name") != name or (arn is not None and response.get("ARN") != secret_id)
                or type(version) is not str
                or not 32 <= len(version) <= 64 or not version.isprintable()
                or type(stages) is not list or "AWSCURRENT" not in stages):
            raise ContractError("Current AWS Secret response differs from its registered name or version")
        return version, _value(response)


class SecretsToKubernetes:
    def __init__(self, adapter_id, *, source, controls, mappings):
        """``mappings``: source secret ID -> (target Secret name, data key)."""
        if not callable(getattr(source, "current", None)):
            raise ContractError("Secret source required")
        if not isinstance(controls, KubernetesHandoffControls):
            raise ContractError("Registered Kubernetes controls required")
        if type(mappings) is not dict or not 1 <= len(mappings) <= 256:
            raise ContractError("Bounded secret mappings required")
        targets = set()
        for secret_id, target in mappings.items():
            if type(secret_id) is not str or not (_SOURCE.fullmatch(secret_id) or _AWS_SECRET_ARN.fullmatch(secret_id)):
                raise ContractError("Source secret ID required")
            if type(target) is not tuple or len(target) != 2 or target in targets:
                raise ContractError("Distinct (Secret, key) targets required")
            targets.add(target)
        self.adapter_id, self.source, self.controls = adapter_id, source, controls
        self.mappings = dict(sorted(mappings.items()))

    def validate(self, command):
        if command.adapter_id != self.adapter_id or command.action not in ACTIONS:
            raise ContractError("Unsupported secret action for this adapter")

    def apply(self, command):
        for secret_id, (name, key) in self.mappings.items():
            uid, revision = _target_revision(self.controls.secret(name))
            _, value = self.source.current(secret_id)
            self.controls.set_secret_value(name, revision, key, base64.b64encode(value).decode(), object_uid=uid)
            del value

    def readback(self, command, now):
        results, matched_revisions = [], []
        for secret_id, (name, key) in self.mappings.items():
            version, value = self.source.current(secret_id)
            target = self.controls.secret(name)
            revision = _target_revision(target)
            matches = _target_matches(target, key, value)
            del value, target
            result = {"source": secret_id, "source_version": version, "target": f"{name}/{key}", "matches": matches}
            results.append(result)
            if matches:
                matched_revisions.append((secret_id, name, key, version, revision, result))
        for secret_id, name, key, version, revision, result in matched_revisions:
            current, value = self.source.current(secret_id)
            target = self.controls.secret(name)
            result["matches"] = (current == version and _target_revision(target) == revision
                                 and _target_matches(target, key, value))
            del value, target
        holds = all(r["matches"] for r in results)
        return EffectObservation(
            command.scope, command.fingerprint,
            EffectStatus.APPLIED if holds else EffectStatus.UNKNOWN, now,
            canonical_json(bounded({"action": command.action, "secrets": results}),
                           limit=8192))


class SecretsManagerToKubernetes(SecretsToKubernetes):
    """AWS Secrets Manager to Kubernetes Secrets."""

    def __init__(self, adapter_id, *, secretsmanager, controls, mappings):
        super().__init__(adapter_id, source=AwsSecretsManagerSource(secretsmanager),
                         controls=controls, mappings=mappings)

    @property
    def sm(self):
        return self.source.client
