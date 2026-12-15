"""Append scoped Azure management activity without issuing a coverage watermark."""

import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
import re
from urllib.parse import parse_qsl, urlsplit

from sova.adapters.azure_arm_inventory import ARM_ORIGIN, ARM_SCOPE
from sova.domain.change_impact import ChangeEvent, ChangeKind
from sova.domain.contracts import ContractError, canonical_json, identifier, utc
from sova.domain.json_documents import json_document


VERSION = "2015-04-01"
_GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?(?:Z|[+-]\d\d:\d\d)", re.ASCII)
_FIELDS = "eventDataId,eventTimestamp,resourceId,subscriptionId,operationName,status"
_MAX_BODY = 262144
_MAX_EVENTS = 2000
_POLICY_PARTS = {"networksecuritygroups", "policyassignments", "roleassignments", "roledefinitions",
                 "routetables", "firewallpolicies", "denyassignments"}


def activity_resource(subscription, path):
    if (type(subscription) is not str or not re.fullmatch(_GUID, subscription)
            or subscription.replace("-", "") == "0" * 32 or type(path) is not str
            or not path.isascii() or not 1 <= len(path) <= 512
            or not re.fullmatch(
                rf"/subscriptions/{subscription}/resourceGroups/[a-z0-9_.()-]{{1,90}}"
                r"/providers/[a-z][a-z0-9.]{1,89}(?:/[a-z0-9_.()-]{1,90}/[a-z0-9_.()-]{1,90}){1,6}",
                path, re.IGNORECASE,
            ) or any(part in (".", "..") for part in path.split("/"))):
        raise ContractError("An exact same-subscription Azure Activity Log resource is required")
    return path.lower()


def _next_page(value, path, query):
    if type(value) is not str or not value.isascii() or not 1 <= len(value) <= 12000:
        raise ContractError("Azure Activity Log continuation is invalid")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc != "management.azure.com"
            or parsed.path.lower() != path.lower() or parsed.fragment):
        raise ContractError("Azure Activity Log continuation left its registered scope")
    try:
        pairs = parse_qsl(parsed.query, strict_parsing=True, max_num_fields=4)
    except ValueError as error:
        raise ContractError("Azure Activity Log continuation is invalid") from error
    params = dict(pairs)
    token = params.get("$skiptoken")
    if (len(params) != len(pairs) or not params.keys() <= {*query, "$skiptoken"}
            or not token or not token.isascii() or not token.isprintable() or len(token) > 8192
            or any(params.get(key, expected) != expected for key, expected in query.items())):
        raise ContractError("Azure Activity Log continuation changed the registered query")
    # Azure may provide only a skip token. Retain the fixed API version and limited selection.
    return query | {"$skiptoken": token}


def _timestamp(value):
    match = _TIMESTAMP.fullmatch(value) if type(value) is str else None
    if match is None:
        raise ContractError("Azure Activity Log timestamp is missing or malformed")
    try:
        micros = utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        raise ContractError("Azure Activity Log timestamp is missing or malformed") from None
    remaining_nanos = int((match[1] or "").ljust(9, "0")[6:])
    return micros, remaining_nanos


def _kind(operation):
    pieces = operation.lower().split("/")
    if pieces[-1] in {"write", "delete"}:
        return ChangeKind.POLICY if _POLICY_PARTS.intersection(pieces) else ChangeKind.RESOURCE
    return ChangeKind.UNCLASSIFIED


class AzureActivityCollector:
    def __init__(self, feed, *, subscription_id, credential, authorize, clock, tenant_id, application_id,
                 collector_id, resources, lookback, transport=None):
        if (not callable(getattr(feed, "record", None)) or not callable(getattr(credential, "get_token", None))
                or not callable(authorize) or not callable(clock) or not isinstance(lookback, timedelta)
                or not timedelta(0) < lookback <= timedelta(days=1)):
            raise ContractError("An Azure Activity Log authority, reader and bounded lookback are required")
        if type(resources) is not dict or not 1 <= len(resources) <= 20:
            raise ContractError("A bounded Azure activity resource registration is required")
        canonical = {}
        for path, binding in resources.items():
            identity = activity_resource(subscription_id, path)
            if identity in canonical or type(binding) not in (list, tuple) or len(binding) != 2:
                raise ContractError("Azure activity resources must have distinct bindings")
            canonical[identity] = (path, identifier(binding[0]), identifier(binding[1]))
        self.feed, self.credential, self.authorize, self.clock = feed, credential, authorize, clock
        self.subscription_id, self.resources, self.lookback = subscription_id, canonical, lookback
        self.tenant_id = identifier(tenant_id)
        self.application_id = identifier(application_id)
        self.collector_id = identifier(collector_id, limit=160)
        self.transport = transport

    def _current(self, token, start):
        now = utc(self.clock())
        if not self.authorize() or now < start or now.timestamp() >= token.expires_on:
            raise ContractError("Azure Activity Log authorization is no longer current")
        return now

    def _event(self, row, resource, first, last):
        if (type(row) is not dict or type(row.get("resourceId")) is not str or row["resourceId"].lower() != resource
                or type(row.get("subscriptionId")) is not str or row["subscriptionId"].lower() != self.subscription_id):
            raise ContractError("Azure returned activity outside the registered resource")
        when, nanos = _timestamp(row.get("eventTimestamp"))
        if not (first, 0) <= (when, nanos) <= (last, 0):
            raise ContractError("Azure returned activity outside the registered time window")
        status = row.get("status")
        if type(status) is not dict or type(status.get("value")) is not str:
            raise ContractError("Azure Activity Log status is missing")
        if status["value"].lower() not in {"succeeded", "success"}:
            return None
        operation = row.get("operationName")
        operation = operation.get("value") if type(operation) is dict else None
        event_id = row.get("eventDataId")
        if (type(operation) is not str or not re.fullmatch(r"[a-zA-Z0-9._/-]{1,256}", operation)
                or type(event_id) is not str or not re.fullmatch(_GUID, event_id.lower())):
            raise ContractError("Azure Activity Log event identity or operation is malformed")
        _, environment, uid = self.resources[resource]
        identity = {"subscription": self.subscription_id, "event": event_id.lower(), "environment": environment, "resource": uid}
        key = sha256(canonical_json(identity).encode()).hexdigest()
        event = ChangeEvent(f"{self.collector_id}:azure-activity-v1:{key}", self.tenant_id,
                            self.application_id, _kind(operation), environment, uid, None, when)
        return event, operation.lower(), nanos

    async def _read(self, token, start, cutoff):
        import httpx

        path = f"/subscriptions/{self.subscription_id}/providers/Microsoft.Insights/eventtypes/management/values"
        seen, rows_seen = {}, 0
        deadline = min(40, token.expires_on - start.timestamp())
        async with asyncio.timeout(deadline):
            async with httpx.AsyncClient(transport=self.transport, follow_redirects=False, trust_env=False,
                                         timeout=httpx.Timeout(5, read=8)) as client:
                for resource, (path_name, _, _) in self.resources.items():
                    start_text, until_text = (value.isoformat().replace("+00:00", "Z") for value in (cutoff, start))
                    query = {
                        "api-version": VERSION, "$select": _FIELDS,
                        "$filter": f"eventTimestamp ge '{start_text}' and eventTimestamp le '{until_text}' and resourceUri eq '{path_name}'",
                    }
                    cursors, params = set(), query
                    for _ in range(12):
                        self._current(token, start)
                        async with client.stream("GET", ARM_ORIGIN + path, params=params, headers={
                            "authorization": "Bearer " + token.token, "accept": "application/json", "accept-encoding": "identity",
                        }) as response:
                            if response.status_code != 200 or response.headers.get_list("content-encoding") not in ([], ["identity"]):
                                raise ContractError("Scoped Azure activity request unavailable")
                            body = bytearray()
                            async for part in response.aiter_raw(chunk_size=8192):
                                body.extend(part)
                                if len(body) > _MAX_BODY:
                                    raise ContractError("Azure Activity Log page exceeds its size bound")
                        page = json_document(body.decode(), _MAX_BODY)
                        rows = page.get("value") if type(page) is dict else None
                        if type(rows) is not list or rows_seen + len(rows) > _MAX_EVENTS:
                            raise ContractError("Malformed or oversized Azure Activity Log window")
                        rows_seen += len(rows)
                        for row in rows:
                            result = self._event(row, resource, cutoff, start)
                            if result:
                                existing = seen.setdefault(result[0].event_id, result)
                                if existing != result:
                                    raise ContractError("Azure Activity Log event conflicts with a prior page")
                        link = page.get("nextLink")
                        if link is None:
                            break
                        params = _next_page(link, path, query)
                        cursor = params["$skiptoken"]
                        if cursor in cursors:
                            raise ContractError("Azure Activity Log continuation did not advance")
                        cursors.add(cursor)
                    else:
                        raise ContractError("Azure Activity Log page limit exceeded")
        return tuple(event for event, _, _ in seen.values())

    def poll(self):
        import httpx

        if not self.authorize():
            raise ContractError("Registered Azure Activity Log scope required")
        token = self.credential.get_token(ARM_SCOPE)
        if (type(getattr(token, "expires_on", None)) is not int or type(getattr(token, "token", None)) is not str
                or not re.fullmatch(r"[A-Za-z0-9_.~/+\-=]{32,8192}", token.token)):
            raise ContractError("A scoped Azure Activity Log credential is required")
        start = utc(self.clock())
        self._current(token, start)
        try:
            events = asyncio.run(self._read(token, start, start - self.lookback))
        except (httpx.HTTPError, TimeoutError, UnicodeError):
            raise ContractError("Scoped Azure activity request unavailable") from None
        recorded = []
        for event in events:
            self._current(token, start)
            if self.feed.record(event, collector_id=self.collector_id) is not False:
                recorded.append(event)
        return tuple(recorded)
