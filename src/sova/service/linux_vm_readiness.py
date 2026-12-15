"""Measure a VM operator observation and a fresh, private HTTPS response.

The worker turns these observations into ordinary plan evidence. The VM
operator file is a local trust handoff, and cannot authenticate a plan or
replace registry qualification, independent controls, or change approval.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import re
import ssl
import time
from urllib.parse import urlsplit

import httpx

from sova.adapters.kubernetes.https import private_file, private_text
from sova.adapters.private_https import address_origin, checked_private_address
from sova.adapters.registration.graph_codec import json_document
from sova.domain.contracts import ContractError, utc
from sova.domain.environments import LINUX_VM_OCI, VM_READINESS
from sova.service.worker import Execution

_FIELDS = {"observation_file", "url", "ca_file", "client_cert_file", "client_key_file"}
_SCOPE = ("tenant_id", "application_id", "environment_id")
_REPORT = {*_SCOPE, "compute_backend", "profile_digest", "image_id",
           "container_state", "health_status", "engine_health", "runtime_healthy", "observed_at",
           "authorizes_execution"}
_MANIFEST = "image_manifest_digest"
_MAX_AGE = timedelta(seconds=60)
_READ_SECONDS = 3
_MAX_BODY = 4096


class LinuxVmReadiness:
    def __init__(self, spec, *, clock=lambda: datetime.now(UTC)):
        if type(spec) is not dict or set(spec) - {"approved_address"} != _FIELDS:
            raise ContractError("Exact VM readiness configuration required")
        for key in _FIELDS - {"url"}:
            path = spec[key]
            if type(path) is not str or len(path) > 1024 or not Path(path).is_absolute():
                raise ContractError("Absolute VM readiness paths required")
        if type(spec["url"]) is not str or not re.fullmatch(
            r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/[a-zA-Z0-9_/-]{1,128}", spec["url"]
        ):
            raise ContractError("Fixed private HTTPS health endpoint required")
        parts = urlsplit(spec["url"])
        try:
            self.port = parts.port or 443
        except ValueError as exc:
            raise ContractError("Invalid VM readiness HTTPS port") from exc
        if parts.port == 0:
            raise ContractError("Invalid VM readiness HTTPS port")
        self.spec, self.clock = dict(spec), clock
        self.url, self.headers, self.extensions = spec["url"], {
            "Cache-Control": "no-cache", "Accept-Encoding": "identity", "Connection": "close",
        }, {}
        if "approved_address" in spec:
            try:
                if type(spec["approved_address"]) is not str:
                    raise ContractError("Private address field must be explicit")
                address = checked_private_address(parts.hostname, spec["approved_address"])
            except ContractError:
                raise ContractError("A registered private VM IP is required") from None
            self.url = address_origin(parts, address) + parts.path
            self.headers["Host"] = parts.netloc
            self.extensions["sni_hostname"] = parts.hostname

    def for_execution(self, factory):
        def build(tenant, application, adapter_id, revision):
            execution = factory(tenant, application, adapter_id, revision)

            def measure(obligation, times):
                if obligation["kind"] != VM_READINESS:
                    return execution.measure(obligation, times)
                return self.measure(tenant, application, obligation)

            return Execution(execution.adapter, measure)
        return build

    def measure(self, tenant, application, obligation):
        result = {"probe": VM_READINESS, "environment_id": obligation["environment_id"]}
        required_fields = _REPORT | {_MANIFEST} if _MANIFEST in obligation else _REPORT
        try:
            observation = private_text(self.spec["observation_file"], limit=8192)
            report = json_document(observation)
            if (type(report) is not dict or report.keys() != required_fields
                    or (_MANIFEST in obligation and report[_MANIFEST] != obligation[_MANIFEST])):
                raise ContractError("Invalid operator observation")
            seen = utc(datetime.fromisoformat(report["observed_at"]))
            checked_at = utc(self.clock())
            if (
                tuple(report[key] for key in _SCOPE) != (tenant, application, obligation["environment_id"])
                or report["profile_digest"] != obligation["profile_digest"]
                or report["compute_backend"] != LINUX_VM_OCI
                or report["image_id"] != obligation["image_id"]
                or report["container_state"] != "running"
                or report["engine_health"] not in ("healthy", "not_configured")
                or report["runtime_healthy"] is not True
                or report["authorizes_execution"] is not False
                or type(report["health_status"]) is not int
                or not 200 <= report["health_status"] < 300
                or not seen <= checked_at < seen + _MAX_AGE
            ):
                raise ContractError("Operator observation is stale or out of scope")
        except (ContractError, OSError, ValueError, TypeError, KeyError):
            return False, {**result, "reason": "vm_observation_missing_invalid_or_stale"}

        seconds = min(_READ_SECONDS, (seen + _MAX_AGE - checked_at).total_seconds())
        status, identity, image, side = self._probe(seconds=seconds)
        if (status != 200 or identity != application or image != obligation["image_id"]
                or side != obligation["app_side"]):
            return False, {**result, "reason": "private_edge_unavailable_or_mismatched",
                           "http_status": status}
        try:
            observed_again = private_text(self.spec["observation_file"], limit=8192)
        except (ContractError, OSError):
            observed_again = None
        if observed_again != observation:
            return False, {**result, "reason": "vm_observation_changed_during_probe"}
        if not seen <= utc(self.clock()) < seen + _MAX_AGE:
            return False, {**result, "reason": "vm_observation_expired_during_probe"}
        return True, {**result, "http_status": status, "vm_observed_at": seen.isoformat(),
                      **({_MANIFEST: report[_MANIFEST]} if _MANIFEST in report else {}),
                      "profile_digest": obligation["profile_digest"], "image_id": image,
                      "app_side": side, "peer_binding": "pinned_address" if self.extensions else "registered_hostname"}

    def _probe(self, *, seconds):
        deadline = time.monotonic() + seconds
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_verify_locations(self.spec["ca_file"])
            with private_file(self.spec["client_key_file"]) as key:
                if not 0 < os.fstat(key.fileno()).st_size <= 16384:
                    return None, None, None, None
                context.load_cert_chain(self.spec["client_cert_file"], f"/dev/fd/{key.fileno()}",
                                        password=lambda: "")
            remaining = deadline - time.monotonic()
            if remaining > 0:
                return asyncio.run(self._read(context, remaining))
        except (ContractError, OSError, httpx.HTTPError, ValueError):
            pass
        return None, None, None, None

    async def _read(self, context, seconds):
        async with (asyncio.timeout(seconds),
                    httpx.AsyncClient(verify=context, timeout=seconds, trust_env=False, follow_redirects=False) as client,
                    client.stream("GET", self.url, headers=self.headers, extensions=self.extensions) as response):
            status = response.status_code
            markers = response.headers.get_list("X-Sova-Deployment")
            if status != 200 or len(markers) != 1 or response.headers.get("content-encoding", "identity") != "identity":
                return status, None, None, None
            body = bytearray()
            async for part in response.aiter_raw():
                if len(body) + len(part) > _MAX_BODY:
                    return status, None, None, None
                body.extend(part)
        document = json_document(body.decode("utf-8"), _MAX_BODY)
        if type(document) is not dict:
            return status, None, None, None
        return status, document.get("application_id"), markers[0], document.get("side")
