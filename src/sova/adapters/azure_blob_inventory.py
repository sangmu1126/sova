"""Enumerate a pinned Azure container prefix through its verified private endpoint."""

import asyncio
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from hashlib import sha256
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from sova.adapters.azure_arm_inventory import AzureArmBinding
from sova.adapters.azure_blob_verification import (
    _API_VERSION, observe_blob_data, registered_blob_account, registered_blob_name, registered_blob_version,
)
from sova.adapters.private_https import address_origin
from sova.domain.contracts import ContractError, canonical_json, digest


MANIFEST_LIMIT = 2 * 1024**2
_PAGE_LIMIT = 256 * 1024
_MAX_PAGES = 32
_MAX_VERSIONS = 1024


@dataclass(frozen=True, slots=True)
class AzureBlobInventoryBinding:
    account: AzureArmBinding
    container: str
    prefix: str
    max_versions: int
    ca_sha256: str

    def __post_init__(self):
        registered_blob_account(self.account)
        if type(self.prefix) is not str or len(self.prefix.encode("utf-8")) > 1024 or not self.prefix.endswith("/"):
            raise ContractError("An exact Azure Blob directory prefix is required")
        registered_blob_name(self.container, self.prefix[:-1])
        if type(self.max_versions) is not int or not 1 <= self.max_versions <= _MAX_VERSIONS:
            raise ContractError("Azure Blob version inventory exceeds its size bound")
        digest(self.ca_sha256)


def _one(node, tag, *, optional=False):
    values = node.findall(tag)
    if not values and optional:
        return None
    if len(values) != 1 or list(values[0]) or values[0].attrib:
        raise ContractError("Invalid or ambiguous Azure Blob inventory fields")
    return values[0].text or ""


def _parse_page(raw, binding, *, marker, length):
    try:
        text = raw.decode("utf-8")
    except UnicodeError as error:
        raise ContractError("Azure Blob inventory must use UTF-8") from error
    if "<!" in text or "\0" in text:
        raise ContractError("Azure Blob inventory forbids XML declarations with embedded data")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise ContractError("Malformed Azure Blob enumeration") from error
    host = binding.account.private_link_host
    if (root.tag != "EnumerationResults" or root.attrib != {"ServiceEndpoint": f"https://{host}/", "ContainerName": binding.container}
            or _one(root, "Prefix") != binding.prefix or (_one(root, "Marker", optional=True) or "") != marker
            or _one(root, "MaxResults") != str(length)
            or any(node.tag not in {"Prefix", "Marker", "MaxResults", "Blobs", "NextMarker"} for node in root)):
        raise ContractError("Azure Blob inventory page is outside the pinned request")
    continuation = _one(root, "NextMarker")
    if len(continuation) > 4096 or any(not 32 < ord(char) < 127 for char in continuation):
        raise ContractError("Invalid Azure Blob continuation marker")
    collections = root.findall("Blobs")
    if len(collections) != 1 or collections[0].attrib or len(collections[0]) > length:
        raise ContractError("Azure Blob inventory page exceeds its requested size")
    rows = []
    for blob in collections[0]:
        if blob.tag != "Blob" or blob.attrib or blob.find("Deleted") is not None or blob.find("Snapshot") is not None:
            raise ContractError("Unexpected record in the Azure Blob version inventory")
        name, version = _one(blob, "Name"), _one(blob, "VersionId")
        registered_blob_name(binding.container, name)
        current = _one(blob, "IsCurrentVersion", optional=True)
        fields = blob.findall("Properties")
        if len(fields) != 1 or current not in (None, "false", "true") or not name.startswith(binding.prefix):
            raise ContractError("Azure Blob does not belong to the selected versioned prefix")
        properties = fields[0]
        size, etag = _one(properties, "Content-Length"), _one(properties, "Etag")
        if (not re.fullmatch(r"[0-9]{1,16}", size) or int(size) > 2**53 - 1
                or _one(properties, "BlobType") != "BlockBlob"):
            raise ContractError("Only bounded Azure block blob versions can be enrolled")
        if '"' not in etag:
            etag = f'"{etag}"'
        registered_blob_version(version, etag)
        rows.append({"blob": name, "version_id": version, "etag": etag, "size": int(size), "current": current == "true"})
    return rows, continuation


async def _list_blob_versions(binding, token, tls, budget, transport, require_current):
    host = binding.account.private_link_host
    connected = address_origin(urlsplit("https://" + host), binding.account.private_endpoint_address)
    endpoint = f"{connected}/{binding.container}"
    headers = {"authorization": "Bearer " + token, "host": host, "accept-encoding": "identity", "x-ms-version": _API_VERSION}
    rows, seen, current, continuations = [], set(), set(), set()
    marker = ""
    async with asyncio.timeout(budget), httpx.AsyncClient(verify=tls, transport=transport, trust_env=False,
                                                          follow_redirects=False, timeout=4) as client:
        for _ in range(_MAX_PAGES):
            length = min(64, binding.max_versions - len(rows) + 1)
            params = {"restype": "container", "comp": "list", "include": "versions", "prefix": binding.prefix, "maxresults": length}
            if marker:
                params["marker"] = marker
            date = format_datetime(require_current(), usegmt=True)
            async with client.stream("GET", endpoint, params=params, headers=headers | {"x-ms-date": date},
                                     extensions={"sni_hostname": host}) as response:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ContractError("Azure Blob inventory page unavailable")
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > _PAGE_LIMIT:
                        raise ContractError("Azure Blob inventory page exceeds its byte limit")
            page, following = _parse_page(bytes(body), binding, marker=marker, length=length)
            for row in page:
                key = row["blob"], row["version_id"]
                if key in seen or (row["current"] and row["blob"] in current):
                    raise ContractError("Azure Blob enumeration changed or repeated a version")
                seen.add(key)
                if row["current"]:
                    current.add(row["blob"])
            rows.extend(page)
            if len(rows) > binding.max_versions:
                raise ContractError("Azure Blob inventory is larger than the registered limit")
            if not following:
                return sorted(rows, key=lambda item: (item["blob"], item["version_id"]))
            if following in continuations:
                raise ContractError("Azure Blob enumeration repeated a continuation marker")
            continuations.add(following)
            marker = following
    raise ContractError("Azure Blob inventory exceeded its registered pagination budget")


def inventory_azure_blob(actor, binding, *, arm_credential, blob_credential, ca_file, authorize,
                         clock=lambda: datetime.now(UTC), inventory_transport=None, blob_transport=None):
    if not isinstance(binding, AzureBlobInventoryBinding):
        raise ContractError("Typed Azure Blob inventory registration required")

    async def read(token, tls, _now, budget, transport, require_current):
        async with asyncio.timeout(budget):
            first = await _list_blob_versions(binding, token, tls, budget, transport, require_current)
            confirmed = await _list_blob_versions(binding, token, tls, budget, transport, require_current)
            if first != confirmed:
                raise ContractError("Azure Blob versions changed during inventory collection")
            return confirmed

    rows, facts, finished, valid_until = observe_blob_data(actor, binding, read, arm_credential=arm_credential,
        blob_credential=blob_credential, ca_file=ca_file, authorize=authorize, clock=clock,
        inventory_transport=inventory_transport, blob_transport=blob_transport)
    return {"version": 1, "source": "azure_blob", "scope": asdict(binding.account.scope),
            "container": binding.container, "prefix": binding.prefix, "observed_at": finished.isoformat(),
            "valid_until": min(valid_until, finished + timedelta(minutes=10)).isoformat(),
            "arm_observation_sha256": facts["observation_sha256"], "versions": rows,
            "versions_sha256": sha256(canonical_json({"versions": rows}, limit=MANIFEST_LIMIT).encode()).hexdigest(),
            "authorizes_execution": False}
