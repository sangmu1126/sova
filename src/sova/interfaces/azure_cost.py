"""Read daily pretax costs for one pinned Azure resource and scope."""

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
import json
import re

from sova.adapters.azure_arm_inventory import ARM_ORIGIN, ARM_SCOPE, AzureFileCredential
from sova.domain.contracts import ContractError, identifier, utc
from sova.domain.json_documents import json_document
from sova.interfaces.azure_inventory import decode_azure_arm_registration, read_pinned_azure_registration


API_VERSION = "2025-03-01"
_MAX_BODY = 32768
_EXPECTED_COLUMNS = {"pretaxcost": "Number", "resourceid": "String", "usagedate": "Number", "currency": "String"}


def _registration(document, now):
    fields = {"version", "arm", "run_id", "start", "end_exclusive", "currency", "tag_keys"}
    if (type(document) is not dict or set(document) != fields
            or type(document["version"]) is not int or document["version"] != 1):
        raise ContractError("Exact Azure cost registration required")
    arm = decode_azure_arm_registration(document["arm"])
    if arm.valid_until <= now:
        raise ContractError("Azure cost registration expired")
    if any(type(document[key]) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", document[key])
           for key in ("start", "end_exclusive")):
        raise ContractError("Exact UTC billing dates required")
    first, last = (date.fromisoformat(document[key]) for key in ("start", "end_exclusive"))
    if not 1 <= (last - first).days <= 7 or last > now.date():
        raise ContractError("One to seven completed UTC days required")
    currency = document["currency"]
    tags = document["tag_keys"]
    if (type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency)
            or type(tags) is not dict or set(tags) != {"tenant", "application", "environment", "run"}
            or any(type(value) is not str or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", value)
                   for value in tags.values()) or len({value.lower() for value in tags.values()}) != 4):
        raise ContractError("Exact cost currency and distinct tenant, application, environment and run tags required")
    return arm, first, last, currency, tags, identifier(document["run_id"], "cost run")


def _query(arm, first, last, tags, run):
    subject = arm.scope
    tag_values = {"tenant": subject.tenant_id, "application": subject.application_id,
                  "environment": subject.environment_id, "run": run}
    filters = [{"dimensions": {"name": "ResourceId", "operator": "In", "values": [arm.resource_id]}}]
    filters.extend({"tags": {"name": tags[key], "operator": "In", "values": [value]}}
                   for key, value in tag_values.items())
    start = datetime.combine(first, time.min, UTC)
    end = datetime.combine(last, time.min, UTC) - timedelta(seconds=1)
    return {
        "type": "ActualCost", "timeframe": "Custom",
        "timePeriod": {"from": start.isoformat(), "to": end.isoformat()},
        "dataset": {
            "granularity": "Daily",
            "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}},
            "grouping": [{"type": "Dimension", "name": "ResourceId"}],
            "filter": {"and": filters},
        },
    }


def _summary(raw, path, resource, first, last, currency):
    response = json_document(raw, _MAX_BODY)
    scope = response.get("id") if type(response) is dict else None
    kind = response.get("type") if type(response) is dict else None
    properties = response.get("properties") if type(response) is dict else None
    if (type(scope) is not str or not re.fullmatch(
            re.escape(path.lower()) + r"/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", scope.lower())
            or type(kind) is not str or kind.lower() != "microsoft.costmanagement/query"
            or type(properties) is not dict or properties.get("nextLink") is not None):
        raise ContractError("Azure cost result is incomplete or outside the registered scope")
    columns, rows = properties.get("columns"), properties.get("rows")
    if (type(columns) is not list or len(columns) != 4 or type(rows) is not list
            or len(rows) > (last - first).days):
        raise ContractError("Azure cost result columns or row count invalid")
    names = []
    for field in columns:
        if type(field) is not dict or type(field.get("name")) is not str:
            raise ContractError("Invalid Azure cost result column")
        name = field["name"].lower()
        if name not in _EXPECTED_COLUMNS or name in names or field.get("type") != _EXPECTED_COLUMNS[name]:
            raise ContractError("Invalid Azure cost result column")
        names.append(name)
    # Decode the already size- and duplicate-checked response without rounding costs through binary floats.
    rows = json.loads(raw, parse_float=Decimal)["properties"]["rows"]
    days, total = set(), Decimal(0)
    with localcontext() as context:
        context.prec = 48
        for values in rows:
            if type(values) is not list or len(values) != len(names):
                raise ContractError("Invalid Azure cost row")
            row = dict(zip(names, values, strict=True))
            usage_day, cost, resource_id = (row[key] for key in ("usagedate", "pretaxcost", "resourceid"))
            day_label = str(usage_day) if type(usage_day) is int else ""
            if (not re.fullmatch(r"[0-9]{8}", day_label) or usage_day in days
                    or type(resource_id) is not str or resource_id.lower() != resource.lower()
                    or row["currency"] != currency or type(cost) not in (int, Decimal)):
                raise ContractError("Azure cost row differs from the registered resource, currency or period")
            try:
                day = datetime.strptime(day_label, "%Y%m%d").date()
            except ValueError:
                raise ContractError("Invalid Azure cost date") from None
            if not first <= day < last:
                raise ContractError("Azure cost date is outside the registered period")
            amount = Decimal(cost)
            if abs(amount) > Decimal("1e18") or not -18 <= amount.as_tuple().exponent <= 18:
                raise ContractError("Azure cost exceeds the supported precision")
            days.add(usage_day)
            total += amount
    if abs(total) > Decimal("1e18"):
        raise ContractError("Azure cost total exceeds the supported range")
    if not rows or not total:
        return None, "azure_billing_no_matching_charges" if not rows else "estimated_zero_not_verified"
    return format(total, "f"), None


async def _fetch(path, query, token, lifetime, transport):
    import httpx

    async with asyncio.timeout(lifetime):
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False) as client:
            async with client.stream(
                "POST", ARM_ORIGIN + path, params={"api-version": API_VERSION},
                json=query, headers={"authorization": "Bearer " + token, "accept": "application/json",
                                     "accept-encoding": "identity"},
            ) as response:
                if response.status_code == 204:
                    return None
                if response.status_code != 200 or response.headers.get_list("content-encoding") not in ([], ["identity"]):
                    raise ContractError("Azure cost query unavailable")
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > _MAX_BODY:
                        raise ContractError("Azure cost response exceeds its size limit")
                return body.decode()


def collect_registered_azure_cost(path, registration_sha256, token_file, *,
                                  clock=lambda: datetime.now(UTC), transport=None):
    import httpx

    document = read_pinned_azure_registration(path, registration_sha256)
    arm, first, last, currency, tags, run = _registration(document, utc(clock()))
    token = AzureFileCredential(token_file, ARM_SCOPE).get_token(ARM_SCOPE)
    query_path = f"/subscriptions/{arm.subscription}/resourceGroups/{arm.resource_group}/providers/Microsoft.CostManagement/query"
    started = utc(clock())
    lifetime = min(8, (arm.valid_until - started).total_seconds(), token.expires_on - started.timestamp())
    if lifetime <= 0 or read_pinned_azure_registration(path, registration_sha256) != document:
        raise ContractError("Current Azure cost authorization required")
    try:
        raw = asyncio.run(_fetch(query_path, _query(arm, first, last, tags, run), token.token, lifetime, transport))
    except (httpx.HTTPError, TimeoutError, UnicodeError):
        raise ContractError("Azure cost query unavailable") from None
    observed = utc(clock())
    if (not started <= observed < arm.valid_until or token.expires_on <= observed.timestamp()
            or read_pinned_azure_registration(path, registration_sha256) != document):
        raise ContractError("Azure cost authorization changed during collection")
    amount, reason = ((None, "azure_billing_no_matching_charges") if raw is None
                      else _summary(raw, query_path, arm.resource_id, first, last, currency))
    return {
        "version": 2, "tenant_id": arm.scope.tenant_id, "application_id": arm.scope.application_id, "run_id": run,
        "observed_at": observed.isoformat(), "start": first.isoformat(), "end_exclusive": last.isoformat(),
        "providers": {"azure": {"source": "azure_cost_management", "status": "unavailable" if amount is None else "provisional",
                                "amount": amount, "currency": currency if amount is not None else None, "reason": reason}},
    }
