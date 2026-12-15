"""Verify a registered Azure Blob version through the private data endpoint."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import hashlib
import re
from time import monotonic
from urllib.parse import quote, urlsplit

import httpx

from sova.adapters.azure_arm_inventory import AzureArmBinding, AzureArmInventory, AzureResourceKind, BLOB_SCOPE
from sova.adapters.private_https import address_origin, registered_tls
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova_security.contracts.authority import require_accept


_MAX_BYTES = 64 * 1024 * 1024
_REQUEST_SECONDS = 25
_API_VERSION = "2023-11-03"


def registered_blob_account(account):
    if (not isinstance(account, AzureArmBinding) or account.kind is not AzureResourceKind.STORAGE_ACCOUNT
            or not account.inspect_blob_service or account.private_endpoint_id is None):
        raise ContractError("Registered Azure account, blob service and private endpoint required")


def registered_blob_path(blob):
    if (type(blob) is not str or not 1 <= len(blob.encode("utf-8")) <= 1024
            or any(not segment or segment in (".", "..") or segment.endswith(".") for segment in blob.split("/"))
            or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in blob)):
        raise ContractError("Exact Azure Blob name required")


def registered_blob_name(container, blob):
    if (type(container) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", container) or "--" in container):
        raise ContractError("Exact Azure Blob container required")
    registered_blob_path(blob)


def registered_blob_version(version_id, etag):
    if (type(version_id) is not str
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{1,7}Z", version_id)
            or type(etag) is not str or not re.fullmatch(r'"[!-~]{1,120}"', etag) or '"' in etag[1:-1]):
        raise ContractError("Exact Azure Blob version and ETag required")
    try:
        datetime.fromisoformat(version_id)
    except ValueError as error:
        raise ContractError("Invalid Azure Blob version timestamp") from error


@dataclass(frozen=True, slots=True)
class AzureBlobReadBinding:
    account: AzureArmBinding
    container: str
    blob: str
    version_id: str
    etag: str
    content_sha256: str
    size: int
    ca_sha256: str

    def __post_init__(self):
        registered_blob_account(self.account)
        registered_blob_name(self.container, self.blob)
        registered_blob_version(self.version_id, self.etag)
        if type(self.size) is not int or not 0 <= self.size <= _MAX_BYTES:
            raise ContractError("Bounded Azure Blob byte size required")
        digest(self.content_sha256)
        digest(self.ca_sha256)


async def _read_version(binding, token, tls, observed_at, seconds, transport):
    account = binding.account
    host = account.private_link_host
    connected = address_origin(urlsplit("https://" + host), account.private_endpoint_address)
    path = f"/{binding.container}/{quote(binding.blob, safe='/')}"
    headers = {"authorization": "Bearer " + token, "host": host, "accept-encoding": "identity",
               "x-ms-version": _API_VERSION, "x-ms-date": format_datetime(observed_at, usegmt=True),
               "if-match": binding.etag}
    checksum = hashlib.sha256()
    read = 0
    async with asyncio.timeout(seconds):
        async with httpx.AsyncClient(verify=tls, transport=transport, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(4, read=8)) as client:
            async with client.stream("GET", connected + path, params={"versionid": binding.version_id},
                                     headers=headers, extensions={"sni_hostname": host}) as response:
                if (response.status_code != 200 or response.headers.get("x-ms-version-id") != binding.version_id
                        or response.headers.get("etag") != binding.etag or "content-range" in response.headers
                        or response.headers.get("content-length") != str(binding.size)
                        or response.headers.get("x-ms-blob-type") != "BlockBlob"):
                    raise ContractError("Azure Blob read did not confirm the registered version")
                async for chunk in response.aiter_raw(chunk_size=65536):
                    read += len(chunk)
                    if read > binding.size:
                        raise ContractError("Azure Blob exceeded the registered byte size")
                    checksum.update(chunk)
    if read != binding.size or checksum.hexdigest() != binding.content_sha256:
        raise ContractError("Azure Blob bytes differ from the registered content")


def observe_blob_data(actor, binding, operation, *, arm_credential, blob_credential, ca_file, authorize,
                      clock, inventory_transport=None, blob_transport=None):
    account, deadline = binding.account, monotonic() + _REQUEST_SECONDS
    require_accept(authorize, actor, binding)

    def authorize_account(subject, supplied):
        if supplied != account:
            raise ContractError("Azure ARM read is outside the registered account")
        require_accept(authorize, subject, binding)

    inventory = AzureArmInventory(
        credential=arm_credential, authorize=authorize_account, clock=clock, transport=inventory_transport,
    )
    facts = inventory.collect(actor, account, deadline=deadline)
    declarations = facts["declarations"]
    blobs = declarations["blob_service"]
    if (declarations["public_network_access"] != "Disabled" or declarations["https_only"] is not True
            or declarations["shared_key_access"] is not False or declarations["public_blob_access"] is not False
            or declarations["minimum_tls"] != "TLS1_2" or declarations["private_link_configuration_matches"] is not True
            or blobs["versioning_enabled"] is not True or blobs["hierarchical_namespace_enabled"] is not False):
        raise ContractError("Azure Blob account protections or versioning are unconfirmed")
    require_accept(authorize, actor, binding)
    tls = registered_tls(ca_file, binding.ca_sha256)
    try:
        credential = blob_credential.get_token(BLOB_SCOPE)
    except Exception:
        raise ContractError("Azure Blob read credential unavailable") from None
    token, expires = getattr(credential, "token", None), getattr(credential, "expires_on", None)
    require_accept(authorize, actor, binding)
    now = utc(clock())
    if (type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_.~/+\-=]{32,8192}", token)
            or type(expires) is not int or not 0 < expires - now.timestamp() <= 5400):
        raise ContractError("Current scoped Azure Blob credential required")
    valid_until = min(account.valid_until, datetime.fromtimestamp(expires, UTC), datetime.fromisoformat(facts["valid_until"]))
    budget = min(deadline - monotonic(), (valid_until - now).total_seconds())
    if budget <= 0 or now < datetime.fromisoformat(facts["observed_at"]):
        raise ContractError("No authorized Azure Blob read window remains")

    def require_current():
        require_accept(authorize, actor, binding)
        finish = utc(clock())
        if not now <= finish < valid_until or monotonic() >= deadline:
            raise ContractError("Azure Blob authorization expired during collection")
        return finish

    try:
        observation = asyncio.run(operation(token, tls, now, budget, blob_transport, require_current))
    except (httpx.HTTPError, OSError):
        raise ContractError("Azure Blob could not be read within the authorized connection") from None
    data_at = require_current()
    recheck = inventory.collect(actor, account, deadline=min(deadline, monotonic() + (valid_until - data_at).total_seconds()))
    if recheck["declarations"] != declarations or datetime.fromisoformat(recheck["observed_at"]) < data_at:
        raise ContractError("Azure Blob account protections changed during the data read")
    return observation, recheck, require_current(), min(valid_until, datetime.fromisoformat(recheck["valid_until"]))


def verify_azure_blob(actor, binding, *, arm_credential, blob_credential, ca_file, authorize,
                      clock=lambda: datetime.now(UTC), inventory_transport=None, blob_transport=None):
    if not isinstance(binding, AzureBlobReadBinding):
        raise ContractError("Typed Azure Blob registration required")
    account = binding.account

    async def read(token, tls, now, budget, transport, _current):
        return await _read_version(binding, token, tls, now, budget, transport)

    _, facts, finish, valid_until = observe_blob_data(actor, binding, read, arm_credential=arm_credential,
        blob_credential=blob_credential, ca_file=ca_file, authorize=authorize, clock=clock,
        inventory_transport=inventory_transport, blob_transport=blob_transport)
    version_identity = {"account_id": account.resource_id, "container": binding.container, "blob": binding.blob,
                        "version_id": binding.version_id, "etag": binding.etag}
    result = {
        "version": 1, "source": "azure_blob", "assurance": "registered_version_content",
        "scope": {"tenant_id": account.scope.tenant_id, "application_id": account.scope.application_id,
                  "environment_id": account.scope.environment_id, "resource_id": account.resource_id},
        "observed_at": finish.isoformat(), "valid_until": min(valid_until, finish + timedelta(minutes=10)).isoformat(),
        "arm_observation_sha256": facts["observation_sha256"], "content_sha256": binding.content_sha256,
        "version_identity_sha256": hashlib.sha256(canonical_json(version_identity).encode()).hexdigest(),
        "size": binding.size, "authorizes_execution": False,
    }
    return result | {"observation_sha256": hashlib.sha256(canonical_json(result).encode()).hexdigest()}
