"""Project an enrolled Azure Container Apps revision without returning its template."""

from dataclasses import dataclass
from datetime import datetime
import re

from sova.domain.contracts import ContractError, canonical_json, digest, utc


REVISION_KIND = "Microsoft.App/containerApps/revisions"
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?\Z", re.ASCII)
_IMAGE = re.compile(r"[^@\s]{1,1024}@sha256:([0-9a-f]{64})\Z", re.ASCII)


def _time(value):
    if type(value) is not str or len(value) > 39:
        raise ContractError("Exact Azure Container Apps revision creation time required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Invalid Container Apps revision creation time") from error


def _name(value):
    return type(value) is str and _NAME.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class AzureContainerRevision:
    name: str
    created_at: datetime
    containers: tuple[tuple[str, str], ...]
    init_containers: tuple[tuple[str, str], ...]

    def __post_init__(self):
        if not _name(self.name):
            raise ContractError("An exact Azure Container Apps revision name is required")
        object.__setattr__(self, "created_at", utc(self.created_at))
        for bound in (self.containers, self.init_containers):
            if type(bound) is not tuple or len(bound) > 64 or any(
                type(item) is not tuple or len(item) != 2 or not _name(item[0]) for item in bound
            ):
                raise ContractError("Bounded, named container image digests required")
            if len({name for name, _ in bound}) != len(bound):
                raise ContractError("Azure revision container names must be unique")
            for _, image in bound:
                digest(image)
        if not self.containers or {name for name, _ in self.containers} & {name for name, _ in self.init_containers}:
            raise ContractError("Azure revision needs an exact, distinct container set")

    @classmethod
    def from_document(cls, value):
        if type(value) is not dict or set(value) != {"name", "created_at", "containers", "init_containers"}:
            raise ContractError("Exact Azure Container Apps revision registration required")
        if any(type(value[key]) is not dict for key in ("containers", "init_containers")):
            raise ContractError("Container image digest maps are required")
        return cls(value["name"], _time(value["created_at"]), tuple(sorted(value["containers"].items())),
                   tuple(sorted(value["init_containers"].items())))


def container_app_route_snapshot(properties):
    configuration = properties.get("configuration")
    if type(configuration) is not dict:
        raise ContractError("Container Apps routing configuration unavailable")
    ingress = configuration.get("ingress")
    if ingress is not None and type(ingress) is not dict:
        raise ContractError("Container Apps ingress readback is invalid")
    # The full ingress stays private: controls such as mTLS, IP restrictions
    # and custom domains can change independently of revision traffic weights.
    return canonical_json({"ingress": ingress, "mode": configuration.get("activeRevisionsMode"),
                           "max_inactive": configuration.get("maxInactiveRevisions"),
                           "latest": properties.get("latestRevisionName"), "ready": properties.get("latestReadyRevisionName"),
                           "environment": properties.get("environmentId"),
                           "managed_environment": properties.get("managedEnvironmentId"),
                           "workload_profile": properties.get("workloadProfileName"),
                           "provisioning_state": properties.get("provisioningState")}, limit=32768)


def _images(template, key):
    rows = template.get(key, [])
    if type(rows) is not list or len(rows) > 64:
        raise ContractError("Azure revision image set is unavailable")
    descriptors = {}
    for row in rows:
        if type(row) is not dict or not _name(row.get("name")) or row["name"] in descriptors:
            raise ContractError("Azure revision has a malformed or duplicate container")
        image = row.get("image")
        match = _IMAGE.fullmatch(image) if type(image) is str else None
        if match is None:
            raise ContractError("Azure revision image is not pinned by digest")
        descriptors[row["name"]] = match.group(1)
    return descriptors


def revision_facts(binding, document, properties, observed_at):
    template = properties.get("template")
    if (document.get("name") != binding.name or _time(properties.get("createdTime")) != binding.created_at
            or binding.created_at > observed_at or type(template) is not dict
            or _images(template, "containers") != dict(binding.containers)
            or _images(template, "initContainers") != dict(binding.init_containers)):
        raise ContractError("Azure revision identity or registered image digests differ")

    def enum(key, values):
        value = properties.get(key)
        return value if type(value) is str and value in values else None

    active, replicas, weight = (properties.get(key) for key in ("active", "replicas", "trafficWeight"))
    return {"name": binding.name, "created_at": binding.created_at.isoformat(),
            "active": active if type(active) is bool else None,
            "replicas": replicas if type(replicas) is int and 0 <= replicas < 2**31 else None,
            "traffic_weight": weight if type(weight) is int and 0 <= weight <= 100 else None,
            "running_state": enum("runningState", {"Running", "Processing", "Stopped", "Degraded", "Failed", "Unknown"}),
            "health_state": enum("healthState", {"Healthy", "Unhealthy", "None"}),
            "provisioning_state": enum("provisioningState", {"Provisioning", "Provisioned", "Failed", "Deprovisioning", "Deprovisioned"}),
            "declared_image_digests_match": True, "runtime_images_verified": False, "request_path_verified": False}
