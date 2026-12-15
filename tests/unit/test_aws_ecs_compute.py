"""ECS source-compute decisions against a stub (no AWS)."""

from datetime import UTC, datetime, timedelta

import pytest

from sova.adapters.aws_ecs_compute import EcsServiceCompute
from sova.domain.contracts import ContractError, EffectCommand, EffectStatus, ResourceScope

PREFIX = "arn:aws:ecs:ap-northeast-2:123456789012:"
CLUSTER = PREFIX + "cluster/c"
SERVICE = PREFIX + "service/c/orders"
CREATED = datetime(2026, 1, 1, tzinfo=UTC)


def service_record(**attributes):
    return {"serviceName": "orders", "clusterArn": CLUSTER, "serviceArn": SERVICE,
            "createdAt": CREATED, "status": "ACTIVE", **attributes}


class Ecs:
    def __init__(self, service, tasks):
        self.service, self.tasks, self.updates = service, tasks, []

    def describe_services(self, *, cluster, services):
        assert cluster == CLUSTER and services == [SERVICE]
        return {"services": [service_record(**self.service)]}

    def get_paginator(self, operation):
        stub = self

        class Pages:
            def paginate(self, *, cluster, serviceName, desiredStatus):
                yield {"taskArns": [t["taskArn"] for t in stub.tasks
                                    if t["desired"] == desiredStatus]}
        return Pages()

    def describe_tasks(self, *, cluster, tasks):
        return {"tasks": [t for t in self.tasks if t["taskArn"] in tasks]}

    def update_service(self, **kwargs):
        self.updates.append(kwargs)
        self.service["desiredCount"] = 0


class Ec2:
    def describe_network_interfaces(self, *, NetworkInterfaceIds):
        return {"NetworkInterfaces": [{"Association": {"PublicIp": "198.51.100.7"}}
                                      for _ in NetworkInterfaceIds]}


def task(arn, last, desired="RUNNING"):
    return {"taskArn": f"{PREFIX}task/c/{arn.encode().hex().ljust(32, '0')}", "lastStatus": last,
            "clusterArn": CLUSTER, "group": "service:orders",
            "desired": desired, "attachments": [{"details": [
                {"name": "networkInterfaceId", "value": "eni-1"}]}]}


def compute(ecs):
    return EcsServiceCompute("ecs", ecs=ecs, ec2=Ec2(), cluster_arn=CLUSTER, service_arn=SERVICE, created_at=CREATED,
                             stop_wait_seconds=0)


def command():
    return EffectCommand(ResourceScope("t", "a", "e", "r"), "op", "stop", "ecs",
                         "stop_source_compute", "op:stop", "b" * 64, "r", 1,
                         datetime.now(UTC) + timedelta(minutes=1), "{}")


def test_desired_zero_is_not_stopped_while_a_task_is_still_going_down():
    ecs = Ecs({"desiredCount": 0, "runningCount": 0, "pendingCount": 0},
              [task("t1", "DEACTIVATING", desired="STOPPED")])
    stopped, detail = compute(ecs).observe()
    assert not stopped and detail["tasks_not_stopped"] == [ecs.tasks[0]["taskArn"].rsplit("/", 1)[-1]]
    ecs.tasks[0]["lastStatus"] = "STOPPED"
    assert compute(ecs).observe()[0]


def test_stopping_is_idempotent_and_the_readback_reads_ecs():
    ecs = Ecs({"desiredCount": 1, "runningCount": 1, "pendingCount": 0},
              [task("t1", "RUNNING")])
    adapter = compute(ecs)
    assert adapter.endpoints() == ["198.51.100.7"]
    adapter.apply(command())
    assert ecs.updates == [{"cluster": CLUSTER, "service": "orders", "desiredCount": 0}]
    assert adapter.readback(command(), datetime.now(UTC)).status == EffectStatus.UNKNOWN
    ecs.service.update(runningCount=0)
    ecs.tasks[0].update(lastStatus="STOPPED", desired="STOPPED")
    adapter.apply(command())
    assert len(ecs.updates) == 1  # already zero: no second change
    assert adapter.readback(command(), datetime.now(UTC)).status == EffectStatus.APPLIED


@pytest.mark.parametrize("response", [
    {"tasks": [], "failures": [{"reason": "MISSING"}]},
    {"tasks": []},
    {"tasks": [task("different", "STOPPED")]},
    {"tasks": [task("known", "STOPPED") | {"group": "service:another"}]},
    {"tasks": [task("known", "STOPPED") | {"group": None}]},
    {"tasks": [task("known", "STOPPED") | {"clusterArn": PREFIX + "cluster/other"}]},
])
def test_unresolved_listed_task_prevents_a_stopped_verdict(response):
    ecs = Ecs({"desiredCount": 0, "runningCount": 0, "pendingCount": 0}, [task("known", "STOPPED")])
    ecs.describe_tasks = lambda **_: response
    adapter = compute(ecs)
    stopped, detail = adapter.observe()
    assert not stopped and not detail["task_inventory_complete"]
    assert detail["tasks_not_stopped"] is None
    assert adapter.readback(command(), datetime.now(UTC)).status == EffectStatus.UNKNOWN
    with pytest.raises(ContractError):
        adapter.endpoints()


def test_ecs_rechecks_the_service_after_a_complete_empty_task_inventory():
    ecs = Ecs({"desiredCount": 0, "runningCount": 0, "pendingCount": 0}, [])
    snapshots = iter([{"desiredCount": 0, "runningCount": 0, "pendingCount": 0},
                      {"desiredCount": 1, "runningCount": 0, "pendingCount": 1}])
    ecs.describe_services = lambda **_: {"services": [service_record(**next(snapshots))]}
    stopped, detail = compute(ecs).observe()
    assert not stopped and detail["task_inventory_complete"] and detail["desired"] == 1


def test_unregistered_names_are_refused():
    with pytest.raises(ContractError):
        EcsServiceCompute("ecs", ecs=Ecs({}, []), ec2=Ec2(), cluster_arn=CLUSTER,
                          service_arn=PREFIX + "service/other/orders", created_at=CREATED)


@pytest.mark.parametrize("change", [
    {"clusterArn": PREFIX + "cluster/other"}, {"serviceArn": None},
    {"createdAt": CREATED + timedelta(minutes=1)},
])
def test_ecs_stale_registration_cannot_change_service_or_prove_it_stopped(change):
    ecs = Ecs({"desiredCount": 1, "runningCount": 0, "pendingCount": 0, **change}, [])
    adapter = compute(ecs)
    with pytest.raises(ContractError, match="identity unconfirmed"):
        adapter.apply(command())
    assert ecs.updates == []
    ecs.service["desiredCount"] = 0
    with pytest.raises(ContractError, match="identity unconfirmed"):
        adapter.readback(command(), datetime.now(UTC))
