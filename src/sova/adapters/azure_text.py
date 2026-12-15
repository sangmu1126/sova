"""Narrow Azure OpenAI text inference after fresh ARM deployment checks."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

from sova.adapters.ai_text_routes import _bounded_post, _openai_text, _require_current, _response_budget, _tokens
from sova.adapters.azure_arm_inventory import (
    ARM_SCOPE, OPENAI_SCOPE, AzureArmBinding, AzureArmInventory, AzureFileCredential, AzureResourceKind,
)
from sova.adapters.private_https import address_origin, registered_tls
from sova.domain.ai_residency import DataPhase
from sova.domain.contracts import ContractError, digest


_GEOGRAPHY = {"koreacentral": "azure-korea", "koreasouth": "azure-korea",
              "japaneast": "azure-japan", "japanwest": "azure-japan"}


@dataclass(frozen=True, slots=True)
class AzureOpenAITextRoute:
    binding: AzureArmBinding
    model_descriptor_sha256: str
    response_model: str
    arm_token_file: str
    inference_token_file: str
    ca_file: str
    ca_sha256: str
    max_tokens: int

    def __post_init__(self):
        _tokens(self.max_tokens, 512)
        digest(self.ca_sha256)
        digest(self.model_descriptor_sha256)
        bound = self.binding
        if (not isinstance(bound, AzureArmBinding) or bound.kind is not AzureResourceKind.FOUNDRY_DEPLOYMENT
                or bound.region not in _GEOGRAPHY or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]", bound.account)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", self.response_model)
                or self.arm_token_file == self.inference_token_file or any(not Path(value).is_absolute()
                    for value in (self.arm_token_file, self.inference_token_file, self.ca_file))):
            raise ContractError("A registered Azure geography and separate credentials are required")

    def invoke(self, endpoint, payload, *, clock, inventory_transport=None, inference_transport=None,
               policy_valid_until=None, authorize_send=None):
        import httpx

        transport_deadline = monotonic() + 15
        bound = self.binding
        if bound.private_endpoint_id is None:
            raise ContractError("A measured Azure Private Link endpoint is required before inference")
        expected_scope = (bound.scope.tenant_id, bound.scope.application_id, bound.scope.environment_id)
        requested_scope = (endpoint.scope.tenant_id, endpoint.scope.application_id, endpoint.scope.environment_id)
        processing = next(rule.locations for rule in endpoint.rules if rule.phase is DataPhase.PROCESSING)
        if (endpoint.provider != "azure-openai" or expected_scope != requested_scope
                or set(processing) != {_GEOGRAPHY[bound.region]}):
            raise ContractError("Azure model processing differs from the registered service geography")
        origin = f"https://{bound.account}.openai.azure.com"
        inventory = AzureArmInventory(
            credential=AzureFileCredential(self.arm_token_file, ARM_SCOPE),
            authorize=lambda actor, supplied: actor == endpoint.scope and supplied == bound,
            clock=clock, transport=inventory_transport,
        )
        try:
            observed = inventory.collect(endpoint.scope, bound, deadline=transport_deadline)
            facts = observed["declarations"]
            if (facts["sku"] != "Standard" or facts["declared_processing_scope"] != "azure_geography"
                    or facts["model_descriptor_sha256"] != self.model_descriptor_sha256
                    or facts["openai_endpoint_sha256"] != hashlib.sha256(origin.encode()).hexdigest()
                    or facts["provisioned"] != "Succeeded" or facts["model_upgrade_policy"] != "NoAutoUpgrade"
                    or facts["private_link_configuration_matches"] is not True
                    or facts["local_key_disabled"] is not True or facts["public_network_access"] != "Disabled"):
                raise ContractError("Azure model inventory differs from the registered private deployment")
            credential = AzureFileCredential(self.inference_token_file, OPENAI_SCOPE).get_token(OPENAI_SCOPE)
            tls = registered_tls(self.ca_file, self.ca_sha256)
            parts = urlsplit(origin)
            connected = address_origin(parts, bound.private_endpoint_address)
            current = _require_current(endpoint, clock)
            expires = datetime.fromtimestamp(credential.expires_on, UTC)
            token_lifetime = (expires - current).total_seconds()
            deadline = min(expires, endpoint.valid_until, bound.valid_until, datetime.fromisoformat(observed["valid_until"]))
            if not 0 < token_lifetime <= 5400:
                raise ContractError("Current short-lived Azure inference credential required")
            if authorize_send is not None:
                current = _require_current(endpoint, authorize_send)
            budget = min(transport_deadline - monotonic(), _response_budget(current, deadline, policy_valid_until))
            if budget <= 0:
                raise ContractError("Current short-lived Azure inference credential required")
            response = asyncio.run(_bounded_post(connected + "/openai/v1/chat/completions", {
                "model": bound.name, "stream": False, "store": False, "n": 1,
                "max_completion_tokens": self.max_tokens, "messages": [{"role": "user", "content": payload}],
            }, tls=tls, token=credential.token, seconds=budget, transport=inference_transport,
                host=parts.netloc, tls_name=parts.hostname))
            budget = _response_budget(_require_current(endpoint, clock), deadline, policy_valid_until)
            answer = _openai_text(response, model=self.response_model, max_tokens=self.max_tokens)
            recheck = inventory.collect(endpoint.scope, bound, deadline=min(transport_deadline, monotonic() + budget))
            if recheck["declarations"] != facts:
                raise ContractError("Azure private model deployment changed during inference")
            if monotonic() >= transport_deadline:
                raise ContractError("Azure model response exceeded its authorized transport window")
            _response_budget(_require_current(endpoint, clock), deadline, policy_valid_until)
            return answer
        except ContractError:
            raise
        except (ValueError, TypeError, OSError, OverflowError, KeyError, AttributeError, httpx.HTTPError):
            raise ContractError("Azure model route unavailable or response unverified") from None
