"""Project scope-bound on-prem estimates from operator-held source records."""

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import re

from sova.domain.contracts import ContractError, ResourceScope, canonical_json, digest, identifier, utc
from sova.domain.costs import COST_CATEGORIES, CostEstimate, CostItem, amount

_MONEY = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,8})?")
_FIXED = tuple(category for category in COST_CATEGORIES if category != "compute")


def _exact(value, fields):
    if type(value) is not dict or set(value) != set(fields.split()):
        raise ContractError("Exact on-prem cost inputs required")


def _decimal(value):
    if type(value) is not str or not _MONEY.fullmatch(value):
        raise ContractError("Bounded decimal cost input required")
    return amount(Decimal(value), "on-prem cost")


def _item(category, value, currency):
    _exact(value, "amount source_ref source_sha256")
    return CostItem(category, _decimal(value["amount"]), currency, value["source_ref"], value["source_sha256"])


def _metered_energy(meter, hours, observed):
    _exact(meter, "id scope start_at end_at start_kwh end_kwh application_share source_ref source_sha256")
    identifier(meter["id"])
    identifier(meter["source_ref"], limit=1024)
    digest(meter["source_sha256"])
    start, end = (utc(datetime.fromisoformat(meter[key])) for key in ("start_at", "end_at"))
    used = _decimal(meter["end_kwh"]) - _decimal(meter["start_kwh"])
    share = _decimal(meter["application_share"])
    duration = end - start
    elapsed = Decimal(duration.days * 86400 + duration.seconds) + Decimal(duration.microseconds).scaleb(-6)
    if (not start < end <= observed or elapsed != hours * 3600 or used < 0 or not 0 < share <= 1
            or meter["scope"] not in {"application", "shared_host"}
            or (meter["scope"] == "application" and share != 1)):
        raise ContractError("The electricity meter window, counter or application allocation does not match")
    return used * share, {"scope": meter["scope"], "start_at": start.isoformat(), "end_at": end.isoformat()}


def read_onprem_cost(spec, scope, now, load):
    try:
        raw, record_sha256 = load(spec["file"])
        digest(record_sha256)
        if type(raw) is not dict or type(raw.get("version")) is not int or raw["version"] not in {1, 2}:
            raise ContractError("Unsupported on-prem estimate version")
        measured = raw["version"] == 2
        _exact(raw, "version tenant_id application_id environment_id currency period_hours workload_sha256 slo_sha256 observed_at valid_until allocation_ref compute recurring"
               + (" meter" if measured else ""))
        expected_pin = spec.get("record_sha256")
        if ((raw["tenant_id"], raw["application_id"], raw["environment_id"]) != (*scope, spec["environment_id"])
                or (expected_pin is not None and record_sha256 != digest(expected_pin))
                or (measured and expected_pin is None)):
            raise ContractError("The on-prem estimate is outside its registered scope or bytes")
        _exact(raw["recurring"], " ".join(_FIXED))
        price = raw["compute"]
        _exact(price, "hardware_purchase rated_lifetime_hours allocation_share electricity_rate source_ref source_sha256"
               + ("" if measured else " measured_kwh"))
        hours, service_life, fraction = map(_decimal, (
            raw["period_hours"], price["rated_lifetime_hours"], price["allocation_share"],
        ))
        if not 0 < hours <= service_life or not 0 < fraction <= 1:
            raise ContractError("Period and application hardware allocation are inconsistent")
        currency = raw["currency"]
        observed, valid_until = (utc(datetime.fromisoformat(raw[field])) for field in ("observed_at", "valid_until"))
        with localcontext() as ctx:
            ctx.prec = 64
            kwh, meter_window = (_metered_energy(raw["meter"], hours, observed)
                                 if measured else (_decimal(price["measured_kwh"]), None))
            depreciation = (_decimal(price["hardware_purchase"]) * hours * fraction / service_life)
            electricity = kwh * _decimal(price["electricity_rate"])
            depreciation = depreciation.quantize(Decimal("0.000001"))
            electricity = electricity.quantize(Decimal("0.000001"))
        inputs_digest = hashlib.sha256(canonical_json({"compute": price, "meter": raw["meter"]}
                                                       if measured else price, limit=4096).encode()).hexdigest()
        digest(price["source_sha256"])
        compute = CostItem("compute", depreciation + electricity, currency, price["source_ref"], inputs_digest)
        estimate = CostEstimate(
            ResourceScope(*scope, raw["environment_id"], "onprem-tco"), currency, hours,
            raw["workload_sha256"], raw["slo_sha256"],
            (compute, *(_item(k, raw["recurring"][k], currency) for k in _FIXED)),
            observed, valid_until, raw["allocation_ref"],
        )
        if not estimate.observed_at <= now or estimate.valid_until - estimate.observed_at > timedelta(days=31):
            raise ContractError("Invalid dated estimate interval")
        return {"state": "fresh" if now < estimate.valid_until else "historical",
                "environment_id": estimate.scope.environment_id, "kind": "estimated",
                "currency": currency, "period_hours": format(hours, "f"),
                "total": format(estimate.total, "f"),
                "depreciation": format(depreciation, "f"), "electricity": format(electricity, "f"),
                "excluding_depreciation": format(estimate.total - depreciation, "f"),
                "items": [{"category": item.category, "amount": format(item.amount, "f")}
                          for item in estimate.items],
                "observed_at": estimate.observed_at.isoformat(), "valid_until": estimate.valid_until.isoformat(),
                "record_sha256": record_sha256, "comparison_authorized": False,
                **({"energy_evidence": {**meter_window, "allocated_kwh": format(kwh, "f")}}
                   if measured else {})}
    except (ContractError, OSError, KeyError, TypeError, ValueError, InvalidOperation):
        return {"state": "unavailable", "reason": "onprem_estimate_invalid_or_unreadable"}
