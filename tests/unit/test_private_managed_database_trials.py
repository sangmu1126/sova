from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from botocore.exceptions import ClientError
import pytest


@pytest.fixture
def harness(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "tests"))
    monkeypatch.syspath_prepend(str(root / "infra/personal-journey"))
    return SimpleNamespace(aws=import_module("qualify_rds_private"), gcp=import_module("qualify_cloud_sql_private"))


def test_rds_read_checks_the_exact_instance_before_fetching_tags(harness):
    aws = harness.aws
    trial = aws.PrivateRds.__new__(aws.PrivateRds)
    trial.name = "sova-private-rds-aabb0000ccff"
    trial.tags = [{"Key": "sova-qualification", "Value": "aabb0000ccff"}]
    observed = []
    row = {"DBInstanceArn": f"arn:aws:rds:{aws.REGION}:{aws.ACCOUNT}:db:"}
    trial.rds = SimpleNamespace(describe_db_instances=lambda **_: {"DBInstances": [row]},
                                list_tags_for_resource=lambda **args: observed.append(args) or {"TagList": []})
    row["DBInstanceArn"] += "foreign"
    with pytest.raises(RuntimeError, match="identity differs"):
        trial.instance()
    assert not observed
    row["DBInstanceArn"] = row["DBInstanceArn"].replace("foreign", trial.name)
    with pytest.raises(RuntimeError, match="does not belong"):
        trial.instance()
    assert observed == [{"ResourceName": row["DBInstanceArn"]}]
    trial.rds.list_tags_for_resource = lambda **_: {"TagList": trial.tags}
    assert trial.instance() is row


def test_rds_access_denial_is_never_treated_as_absence(harness):
    trial = harness.aws.PrivateRds.__new__(harness.aws.PrivateRds)
    trial.name = "sova-private-rds-aabb0000ccff"

    def fail(code):
        def read(**_):
            raise ClientError({"Error": {"Code": code}}, "DescribeDBInstances")
        return read

    trial.rds = SimpleNamespace(describe_db_instances=fail("DBInstanceNotFound"))
    assert trial.instance() is None
    trial.rds.describe_db_instances = fail("AccessDenied")
    with pytest.raises(ClientError, match="AccessDenied"):
        trial.instance()


def test_cloud_sql_endpoint_refuses_different_service_attachment(harness, monkeypatch):
    gcp = harness.gcp
    monkeypatch.setattr(gcp, "PROJECT", "trial-project")
    trial = gcp.PrivateTrial.__new__(gcp.PrivateTrial)
    trial.name = "sova-psc-sql-aabb0000ccff"
    trial.network = "projects/trial-project/global/networks/owned"
    trial.subnet = f"projects/trial-project/regions/{gcp.REGION}/subnetworks/owned"
    trial.peer = SimpleNamespace(description="Disposable trial")
    calls = []
    monkeypatch.setattr(gcp, "cloud", lambda *args, **kwargs: calls.append(args))
    address = {"address": "10.239.90.5", "addressType": "INTERNAL"}
    wrong_forward = {"network": trial.network, "IPAddress": address["address"], "pscConnectionStatus": "ACCEPTED",
                     "target": f"projects/other-project/regions/{gcp.REGION}/serviceAttachments/foreign"}
    trial.endpoint = {"addresses": address, "forwarding-rules": wrong_forward}.get
    with pytest.raises(RuntimeError, match="unrelated"):
        trial.create_endpoint(f"projects/producer/regions/{gcp.REGION}/serviceAttachments/owned")
    assert [call[:3] for call in calls] == [
        ("compute", "addresses", "create"), ("compute", "forwarding-rules", "create"),
    ]


def test_cloud_sql_operation_cannot_be_used_for_a_different_project(harness, monkeypatch):
    gcp = harness.gcp
    monkeypatch.setattr(gcp, "PROJECT", "trial-project")
    operation = {"name": "aabb0000ccff-test", "targetId": "expected", "targetProject": "foreign", "status": "DONE"}
    with pytest.raises(RuntimeError, match="operation identity"):
        gcp._operation(SimpleNamespace(), operation, "expected", timeout=10)


def test_cloud_sql_keeps_the_provider_certificate_name_including_its_trailing_dot(harness, monkeypatch, tmp_path):
    gcp = harness.gcp
    certificate = "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----"
    monkeypatch.setattr(gcp, "cloud", lambda *args: [{"ca_cert": {"cert": certificate}}])
    trial = SimpleNamespace(name="trial-instance", directory=tmp_path)
    dns = "instance.project.asia-northeast3.sql.goog."
    host, ca = gcp.server_trust(trial, {"dnsName": dns})
    assert host == dns and ca.read_text() == certificate + "\n"
    with pytest.raises(RuntimeError, match="could not be bound"):
        gcp.server_trust(trial, {"dnsName": "other.provider.example."})
