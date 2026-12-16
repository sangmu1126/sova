"""Secret handoff from GCP Secret Manager to Kubernetes Secrets (on premises).

The source answers with the secret's ``latest`` version, the most recently
created version. Access to a disabled latest version is refused. The payload's
CRC32C checksum, when Secret Manager sends one, is checked before the value
is used, so a corrupted read never reaches the target. The rest - patching
only pre-created Secrets, readback against the source's current value, no
value or digest in any observation - is shared with the AWS source
(``secrets_handoff``).

Disabling or destroying the source versions, so that the copy left in the
cloud stops working, is a separate approved step.
"""

import base64
import re

from sova.adapters.gcp_rest import GcpApiError, GcpRest
from sova.adapters.secrets_handoff import MAX_SECRET_BYTES, SecretsToKubernetes
from sova.domain.contracts import ContractError

API = "https://secretmanager.googleapis.com/v1"
_SECRET = re.compile(r"[A-Za-z0-9_-]{1,255}")


def _crc32c_table():
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x82F63B78 if crc & 1 else crc >> 1
        table.append(crc)
    return table


_TABLE = _crc32c_table()


def crc32c(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


class GcpSecretManagerSource:
    def __init__(self, rest):
        if not isinstance(rest, GcpRest):
            raise ContractError("GCP REST access required")
        self.rest = rest

    def current(self, secret_id):
        if type(secret_id) is not str or not _SECRET.fullmatch(secret_id):
            raise ContractError("Secret Manager secret ID required")
        try:
            response = self.rest.get(f"{API}/projects/{self.rest.project}/secrets/{secret_id}"
                                     "/versions/latest:access")
        except GcpApiError:  # the provider's message is not passed on
            raise ContractError(f"Source secret unavailable: {secret_id}") from None
        name = response.get("name") if type(response) is dict else None
        project = re.escape(self.rest.project)
        resource = re.fullmatch(rf"projects/(?:{project}|[1-9][0-9]{{0,23}})/secrets/"
                                rf"{re.escape(secret_id)}/versions/([1-9][0-9]{{0,18}})", name) if type(name) is str else None
        if resource is None:
            raise ContractError("Current GCP Secret response differs from the requested resource")
        payload = response.get("payload")
        data = payload.get("data") if type(payload) is dict else None
        if type(data) is not str or len(data) > 4 * ((MAX_SECRET_BYTES + 2) // 3):
            raise ContractError("Secret without a value")
        try:
            value = base64.b64decode(data, validate=True)
        except ValueError:
            raise ContractError("Invalid Secret Manager encoding") from None
        if len(value) > MAX_SECRET_BYTES:
            raise ContractError("Secret value exceeds the registered byte range")
        expected = payload.get("dataCrc32c")
        if expected is not None:
            if type(expected) is str and re.fullmatch(r"[0-9]{1,10}", expected):
                expected = int(expected)
            if type(expected) is not int or crc32c(value) != expected:
                raise ContractError(f"Source secret failed its checksum: {secret_id}")
        return resource[1], value


class SecretManagerToKubernetes(SecretsToKubernetes):
    """GCP Secret Manager to Kubernetes Secrets."""

    def __init__(self, adapter_id, *, rest, controls, mappings):
        super().__init__(adapter_id, source=GcpSecretManagerSource(rest), controls=controls,
                         mappings=mappings)
