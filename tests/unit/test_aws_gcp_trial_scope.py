"""Provider boundaries for the disposable direct cloud qualification."""

from base64 import b64encode
from contextlib import contextmanager, nullcontext
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from psycopg.conninfo import conninfo_to_dict
import pytest

@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra/personal-journey"))
    return import_module("qualify_aws_gcp")


def test_cleanup_reaches_gcp_after_aws_session_failure(runner):
    report = {"cleanup": {}}

    def failed_auth():
        raise RuntimeError("AWS identity unavailable")

    gcp = SimpleNamespace(cleanup=lambda: {"instance": False, "disk": False})
    assert runner.reconcile(failed_auth, gcp, report) is False
    assert report["cleanup"] == {
        "aws": {"verified_absent": False, "error_type": "RuntimeError"},
        "gcp": {"verified_absent": True},
    }


def test_gcp_cleanup_retires_local_key_even_when_cloud_readback_fails(runner, tmp_path):
    module = import_module("gcp_native_trial")
    key = tmp_path / "source-ssh"
    key.touch(mode=0o600)

    def failed_readback():
        assert not key.exists()
        raise RuntimeError("GCP readback unavailable")

    receipt = tmp_path / "result.json"
    with pytest.raises(RuntimeError, match="readback unavailable"):
        module._finish_trial(receipt, SimpleNamespace(cleanup=failed_readback), {})
    report = json.loads(receipt.read_text())
    assert report["local_access_key_absent"] and not report["gcp_cleanup_verified"] and report["completed_at"]


def test_cost_capture_records_missing_measurement_and_preserves_interrupt(runner, tmp_path, monkeypatch):
    source = object()
    artifact = tmp_path / "gcp-footprint.json"
    capture = Mock(side_effect=[None, RuntimeError("private provider detail"), InterruptedError()])
    monkeypatch.setattr(runner, "capture", capture)
    assert runner.measure_gcp_footprint(tmp_path, source, "123") == {"state": "OBSERVED", "artifact": artifact.name}
    assert runner.measure_gcp_footprint(tmp_path, source, "123") == {"state": "UNKNOWN", "error_type": "RuntimeError"}
    with pytest.raises(InterruptedError):
        runner.measure_gcp_footprint(tmp_path, source, "123")
    assert capture.call_count == 3
    capture.assert_called_with(source, "123", artifact)


def test_initial_preflight_never_mutates_either_provider(runner, tmp_path, monkeypatch):
    calls = []

    class Aws:
        def __init__(self, *_):
            pass

        def preflight(self):
            calls.append("aws")
            raise RuntimeError("AWS test authorization unavailable")

    class Gcp:
        def __init__(self, *_args, **_kwargs):
            pass

        def provision(self, _image):
            pytest.fail("GCP provisioning after failed AWS preflight")

        def cleanup(self):
            pytest.fail("Cleanup without an owned provisioning attempt")

    monkeypatch.setattr(runner, "AWSPeer", Aws)
    monkeypatch.setattr(runner, "Source", Gcp)
    with pytest.raises(RuntimeError, match="AWS test authorization"):
        runner.run(tmp_path / "trial", "aws-to-gcp", "default")
    assert calls == ["aws"]


def test_aws_refuses_the_team_profile_before_using_aws_sdk(runner, tmp_path, monkeypatch):
    def network(*_args, **_kwargs):
        pytest.fail("A non-personal AWS profile was used")

    monkeypatch.setattr("aws_direct_trial.boto3.Session", network)
    with pytest.raises(ValueError, match="personal AWS profile"):
        runner.AWSPeer(tmp_path, "123456789abc", "bravo-personal")


@pytest.mark.parametrize("scope", ["aws-gcp", "aws-linux"])
def test_direct_online_replication_has_a_pinned_peer_and_no_inline_credentials(runner, tmp_path, monkeypatch, scope):
    canary = import_module("gcp_rke2_canary")
    monkeypatch.setattr(canary, "reserve", lambda count: list(range(6100, 6100 + count)))
    owned = canary.TrialConfig(tmp_path, "123456789abc", scope=scope)
    with pytest.raises(ValueError, match="No private direct replication"):
        owned.subscription_conninfo("source")
    owned.enable_direct_replication()
    for side, name in (("source", "src"), ("target", "tgt")):
        binding = conninfo_to_dict(owned.subscription_conninfo(side))
        assert binding == {
            "host": owned.certs[side, "db"][0], "hostaddr": "127.0.0.1",
            "port": str(canary.CLOUD_REPLICATION_PORT), "dbname": owned.names[name],
            "user": canary.REPLICATION_ROLE, "passfile": canary.CLOUD_REPLICATION_PASSFILE,
            "sslmode": "verify-full", "sslrootcert": canary.CLOUD_REPLICATION_CA, "connect_timeout": "5",
        }
    assert owned.direct_replication_passwords["source"] != owned.direct_replication_passwords["target"]
    foreign = canary.TrialConfig(tmp_path, "123456789abc", scope="gcp-rke2")
    with pytest.raises(ValueError, match="isolated VM peer relays"):
        foreign.enable_direct_replication()


def test_cloud_intake_entrypoint_imports_without_pytest_fixture_modules():
    root = Path(__file__).resolve().parents[2]
    paths = (root / "tests", root / "infra/personal-journey")
    inherited = os.environ.get("PYTHONPATH", "")
    environment = os.environ | {
        "PYTHONPATH": os.pathsep.join([*map(str, paths), inherited]),
        "AWS_CONFIG_FILE": "/dev/null", "AWS_SHARED_CREDENTIALS_FILE": "/dev/null", "AWS_EC2_METADATA_DISABLED": "true",
    }
    result = subprocess.run([sys.executable, "-c", "from direct_cloud_intake import pinned_postgres"],
                            env=environment, cwd=root, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("intake_ready", (True, False))
def test_aws_linux_trial_requires_independent_durable_intake_before_cloud_provisioning(
        runner, tmp_path, monkeypatch, intake_ready):
    module = import_module("qualify_aws_linux_vm")
    events = []
    continuity = object()
    config = SimpleNamespace(run_id="123456789abc", ports={"service": 6060}, source_digest="fixture-image",
                             enable_direct_replication=lambda: None)

    @contextmanager
    def local(_config, report):
        events.append("linux-ready")
        try:
            yield
        finally:
            report["local_target_removed"] = True
            events.append("linux-retired")

    @contextmanager
    def intake(_config, pg, report):
        assert pg == tmp_path
        if not intake_ready:
            raise RuntimeError("intake is unavailable")
        events.append("intake-ready")
        try:
            yield continuity
        finally:
            report["durable_intake_local_control"] = {"database_stopped": True, "files_removed": True}
            events.append("intake-retired")

    def provision(_image):
        events.append("aws-provisioning")
        return "instance", "endpoint"

    def verify(_config, _digest, report, **args):
        assert args["continuity"] is continuity and args["providers"] == ("aws", "onprem-linux")
        assert report["durable_intake_ready_before_aws"]
        events.append("workflow")

    def cleanup(_directory, _profile, report):
        report.update(aws_cleanup_verified=True, aws_key_absent=True)
        events.append("aws-retired")

    aws = SimpleNamespace(preflight=lambda: object(), inventory=lambda: {}, get_eice_role=lambda: object(),
                          provision=provision, workload=lambda *_: nullcontext())
    monkeypatch.setattr(module, "TrialConfig", lambda *_, **__: config)
    monkeypatch.setattr(module, "reserve", lambda _: (6061,))
    monkeypatch.setattr(module, "lima_workload", local)
    monkeypatch.setattr("direct_cloud_intake.owned_cloud_intake", intake)
    monkeypatch.setattr(module, "aws_trial_role_lock", nullcontext)
    monkeypatch.setattr(module, "AWSPeer", lambda *_: aws if intake_ready else pytest.fail("AWS client created"))
    monkeypatch.setattr(module, "confirm_private_peer", lambda *_: None)
    monkeypatch.setattr(module, "perform", verify)
    monkeypatch.setattr(module, "reconcile_aws", cleanup)

    directory = tmp_path / "owned"
    options = {"preflight_only": False, "allow_temporary_role": True, "intake_postgres": tmp_path}
    if intake_ready:
        report = module.run(directory, "default", **options)
        assert report["passed"] and not report["continuous_service_qualified"]
        assert events == ["linux-ready", "intake-ready", "aws-provisioning", "workflow", "aws-retired",
                          "intake-retired", "linux-retired"]
    else:
        with pytest.raises(RuntimeError, match="intake is unavailable"):
            module.run(directory, "default", **options)
        assert events == ["linux-ready", "linux-retired"]
        assert not json.loads((directory / "result.json").read_text())["aws_provisioning_started"]


@pytest.mark.parametrize("observed_address", ["127.0.0.1", "0.0.0.0"])
def test_direct_online_relay_requires_the_vm_loopback_listener(runner, tmp_path, monkeypatch, observed_address):
    canary = import_module("gcp_rke2_canary")
    publisher = canary.ReplicationPublisher("db.source.example", "source_orders", 6101, b"fixture", "a" * 43)
    config = SimpleNamespace(sources={}, directory=tmp_path, publisher_for=lambda side: publisher if side == "target" else None,
                             ports={("source", "db"): 6101, ("target", "db"): 6102, ("target", "app"): 6103})

    def shell(args, **_):
        if args[-1].startswith("ss -H"):
            return f"LISTEN 0 128 {observed_address}:{canary.CLOUD_REPLICATION_PORT} 0.0.0.0:*\n".encode()
        return b""

    @contextmanager
    def daemon(args, _log, ports):
        assert ports == [6102, 6103]
        assert args[args.index("-R") + 1] == f"127.0.0.1:{canary.CLOUD_REPLICATION_PORT}:127.0.0.1:6101"
        yield

    monkeypatch.setattr(canary, "execute", shell)
    monkeypatch.setattr(canary, "upload_script", lambda *_: b"fixture")
    monkeypatch.setattr(canary, "daemon", daemon)
    workload = canary.vm_workload(config, "target", "gce", ["ssh"], "owned-peer")
    if observed_address == "127.0.0.1":
        with workload:
            pass
    else:
        with pytest.raises(RuntimeError, match="owned loopback address"), workload:
            pytest.fail("A non-loopback listener reached the migration workflow")


def test_direct_eice_failure_does_not_start_gce_and_retires_its_local_key(runner, tmp_path, monkeypatch):
    directory = tmp_path / "direct"
    calls = []

    def fail_before_compute(_image):
        (directory / "aws-ssh").touch(mode=0o600)
        raise RuntimeError("The owned endpoint did not reach readiness")

    def cleanup_aws():
        assert not (directory / "aws-ssh").exists()
        calls.append("aws-cleanup")
        return {"vpc": []}

    aws = SimpleNamespace(preflight=lambda: {"ImageId": "fixture-ami"}, get_eice_role=lambda: object(),
                          inventory=lambda: {}, provision=fail_before_compute, cleanup=cleanup_aws)
    gcp = SimpleNamespace(preflight=lambda: calls.append("gcp-preflight"),
                          provision=lambda _: pytest.fail("GCE launch preceded EC2 readiness"), cleanup=lambda: {})
    monkeypatch.setattr(runner, "AWSPeer", lambda *_: aws)
    monkeypatch.setattr(runner, "Source", lambda *_, **__: gcp)
    monkeypatch.setattr(runner, "cloud", lambda *_, **__: {"name": runner.GCE_IMAGE, "status": "READY",
                                                         "architecture": "X86_64"})
    with pytest.raises(RuntimeError, match="endpoint did not reach readiness"):
        runner.run(directory, "aws-to-gcp", "default")
    report = json.loads((directory / "result.json").read_text())
    assert calls == ["gcp-preflight", "aws-cleanup"]
    assert report["cleanup_verified"] is True
    assert set(report["local_access_keys"]) == {"aws", "gcp"}
    assert all(state["verified_absent"] for state in report["local_access_keys"].values())


@pytest.mark.parametrize("direction, aws_side", [("aws-to-gcp", "source"), ("gcp-to-aws", "target")])
def test_second_cloud_does_not_start_until_the_aws_workload_proves_private_readiness(
    runner, tmp_path, monkeypatch, direction, aws_side,
):
    directory = tmp_path / "direct"
    calls = []

    @contextmanager
    def aws_workload(config, side, instance, endpoint, port):
        assert (side, instance, endpoint, port) == (aws_side, "aws-instance", "endpoint", 7000)
        calls.append(("aws-workload", side))
        yield

    def deny_readiness(config, side, digest):
        assert (side, digest) == (aws_side, config.source_digest)
        receipt = json.loads((directory / "result.json").read_text())
        assert receipt["phase"] == "aws_workload_preparing"
        calls.append(("aws-readiness", side))
        raise RuntimeError("AWS private workload is unavailable")

    aws = SimpleNamespace(preflight=lambda: {"ImageId": "fixture-ami"}, get_eice_role=lambda: object(),
                          inventory=lambda: {}, provision=lambda _: ("aws-instance", "endpoint"),
                          workload=aws_workload, cleanup=lambda: {})
    gcp = SimpleNamespace(preflight=lambda: None,
                          provision=lambda _: pytest.fail("GCE launch preceded AWS workload readiness"), cleanup=lambda: {})
    monkeypatch.setattr(runner, "AWSPeer", lambda *_: aws)
    monkeypatch.setattr(runner, "Source", lambda *_, **__: gcp)
    monkeypatch.setattr(runner, "cloud", lambda *_, **__: {"name": runner.GCE_IMAGE, "status": "READY",
                                                         "architecture": "X86_64"})
    monkeypatch.setattr(runner, "TrialConfig", lambda *_, **__: SimpleNamespace(
        source_digest="fixture-image", iap_port=7001, ports={}))
    monkeypatch.setattr(runner, "reserve", lambda _: (7000,))
    monkeypatch.setattr(runner, "confirm_private_peer", deny_readiness)
    with pytest.raises(RuntimeError, match="AWS private workload is unavailable"):
        runner.run(directory, direction, "default")
    assert calls == [("aws-workload", aws_side), ("aws-readiness", aws_side)]
    receipt = json.loads((directory / "result.json").read_text())
    assert (receipt["phase"], receipt["outcome_phase"], receipt["cleanup_verified"]) == (
        "finished", "aws_workload_preparing", True,
    )


def test_run_retires_the_other_key_even_when_one_path_is_not_its_own_key(runner, tmp_path):
    aws = tmp_path / "aws-ssh"
    gcp = tmp_path / "source-ssh"
    aws.mkdir()
    gcp.touch(mode=0o600)
    assert runner.retire_access_keys(tmp_path) == {
        "aws": {"verified_absent": False, "error_type": "RuntimeError"},
        "gcp": {"verified_absent": True},
    }
    assert aws.is_dir() and not gcp.exists()


def test_cleanup_runs_even_if_its_progress_checkpoint_cannot_be_written(runner, tmp_path, monkeypatch):
    called = []
    original_save = runner.save

    def unavailable(path, receipt):
        if receipt.get("phase") == "cleanup":
            raise OSError("checkpoint storage unavailable")
        original_save(path, receipt)

    def fail_provisioning(_image):
        raise RuntimeError("AWS setup is unavailable")

    aws = SimpleNamespace(preflight=lambda: {"ImageId": "fixture-ami"}, get_eice_role=lambda: object(),
                          inventory=lambda: {}, provision=fail_provisioning,
                          cleanup=lambda: called.append("aws") or {})
    gcp = SimpleNamespace(preflight=lambda: None, cleanup=lambda: called.append("gcp") or {})
    monkeypatch.setattr(runner, "AWSPeer", lambda *_: aws)
    monkeypatch.setattr(runner, "Source", lambda *_, **__: gcp)
    monkeypatch.setattr(runner, "cloud", lambda *_, **__: {"name": runner.GCE_IMAGE, "status": "READY",
                                                         "architecture": "X86_64"})
    monkeypatch.setattr(runner, "save", unavailable)
    with pytest.raises(OSError, match="checkpoint storage unavailable"):
        runner.run(tmp_path / "trial", "aws-to-gcp", "default")
    assert sorted(called) == ["aws", "gcp"]


@pytest.mark.parametrize("mode", ["symbolic-receipt", "unsafe-directory", "wrong-provider", "pending-preflight"])
def test_direct_cleanup_rejects_an_unproven_local_run_before_provider_calls(runner, tmp_path, monkeypatch, mode):
    directory = tmp_path / "owned"
    directory.mkdir(mode=0o700)
    if mode == "unsafe-directory":
        directory.chmod(0o755)
    document = {"schema_version": 1, "direction": "aws-to-gcp", "provisioning_started": True,
                "scope": "direct-private-order-canary", "aws_account": runner.ACCOUNT,
                "aws_region": runner.AWS_REGION, "gcp_project": runner.PROJECT,
                "gcp_zone": runner.ZONE, "run_id": "123456789abc"}
    if mode == "wrong-provider":
        document["gcp_project"] = "other-project"
    if mode == "pending-preflight":
        document["provisioning_started"] = False
    file = directory / "result.json"
    if mode == "symbolic-receipt":
        external = tmp_path / "another-run.json"
        external.touch(mode=0o600)
        external.write_text(json.dumps(document))
        file.symlink_to(external)
    else:
        file.touch(mode=0o600)
        file.write_text(json.dumps(document))
    key = directory / "aws-ssh"
    key.touch(mode=0o600)
    monkeypatch.setattr(runner, "Source", lambda *_, **__: pytest.fail("Unexpected GCP client creation"))
    monkeypatch.setattr(runner, "AWSPeer", lambda *_, **__: pytest.fail("Unexpected AWS client creation"))
    with pytest.raises(ValueError, match="Cleanup requires|Unreadable private operator file"):
        runner.run(directory, "aws-to-gcp", "default", cleanup_only=True)
    assert key.exists()


def test_read_only_preflight_reports_missing_eice_without_stopping_gcp_checks(runner, tmp_path, monkeypatch):
    aws = SimpleNamespace(preflight=lambda: {"ImageId": "fixture-ami"}, get_eice_role=lambda: None,
                          inventory=lambda: {}, prepare_temporary_role=lambda: pytest.fail("Role created"))
    checks = []
    gcp = SimpleNamespace(preflight=lambda: checks.append("gcp"), provision=lambda *_: pytest.fail("VM created"))
    monkeypatch.setattr(runner, "AWSPeer", lambda *_: aws)
    monkeypatch.setattr(runner, "Source", lambda *_, **__: gcp)
    monkeypatch.setattr(runner, "cloud", lambda *_, **__: {"name": runner.GCE_IMAGE, "status": "READY",
                                                         "architecture": "X86_64"})
    receipt = runner.run(tmp_path / "read", "aws-to-gcp", "default", preflight_only=True)
    assert checks == ["gcp"] and receipt["preflight_passed"] is True
    assert receipt["provisioning_ready"] is False and receipt["provisioning_started"] is False
    assert receipt["aws_access_mode"] == "eice-role-absent"
    with pytest.raises(RuntimeError, match="Instance Connect role is absent"):
        runner.run(tmp_path / "changes-not-authorized", "aws-to-gcp", "default")
    assert checks == ["gcp"]


@pytest.mark.parametrize("state", ("create-in-progress", "create-failed"))
@pytest.mark.parametrize("instance_type", ("t3.small", "c7i.large"))
def test_disposable_compute_waits_for_its_private_endpoint(runner, tmp_path, monkeypatch, state, instance_type):
    from aws_direct_trial import ACCOUNT, REGION

    peer = object.__new__(runner.AWSPeer)
    peer.name, peer.run_id, peer.filters = "owned-trial", "123456789abc", []
    peer.key = tmp_path / "probe-key"
    peer.key.with_suffix(".pub").write_text("ssh-ed25519 synthetic-public-key\n")
    monkeypatch.setattr("aws_direct_trial.subprocess.run", lambda *_args, **_options: None)
    ec2 = Mock()
    peer.ec2 = ec2
    ec2.describe_instance_type_offerings.return_value = {"InstanceTypeOfferings": [
        {"InstanceType": "c7i.large", "Location": REGION + "c"},
        {"InstanceType": "c7i.large", "Location": REGION + "a"},
        {"InstanceType": "c7i.xlarge", "Location": "other-region"},
    ]}
    ec2.create_vpc.return_value = {"Vpc": {"VpcId": "owned-vpc"}}
    ec2.create_subnet.return_value = {"Subnet": {"SubnetId": "owned-subnet"}}
    ec2.create_internet_gateway.return_value = {"InternetGateway": {"InternetGatewayId": "owned-igw"}}
    ec2.describe_route_tables.return_value = {"RouteTables": [{"RouteTableId": "owned-routes"}]}
    ec2.create_security_group.side_effect = [{"GroupId": "owned-instance-sg"}, {"GroupId": "owned-endpoint-sg"}]
    ec2.describe_security_groups.return_value = {"SecurityGroups": [{"IpPermissionsEgress": []}]}
    ec2.create_instance_connect_endpoint.return_value = {
        "InstanceConnectEndpoint": {"InstanceConnectEndpointId": "owned-endpoint"}
    }
    ec2.describe_instance_connect_endpoints.return_value = {"InstanceConnectEndpoints": [
        {"InstanceConnectEndpointId": "owned-endpoint", "OwnerId": ACCOUNT, "State": state}
    ]}

    def paused_wait(read, accepted, *, seconds):
        assert seconds == 480 and not accepted(read())
        raise RuntimeError("Observed private endpoint timeout")

    monkeypatch.setattr("aws_direct_trial.wait_for", paused_wait)
    message = "timeout" if state == "create-in-progress" else "owned ready state"
    with pytest.raises(RuntimeError, match=message):
        peer.provision({"ImageId": "disposable-ami", "RootDeviceName": "/dev/sda1"}, instance_type=instance_type)
    assert ec2.create_subnet.call_args.kwargs.get("AvailabilityZone") == (
        REGION + "a" if instance_type == "c7i.large" else None
    )
    ec2.describe_instance_connect_endpoints.assert_called_once_with(
        InstanceConnectEndpointIds=["owned-endpoint"], Filters=[])
    ec2.run_instances.assert_not_called()


@pytest.mark.parametrize("instance_type,error", [("c7i.large", RuntimeError), ("c7i.xlarge", ValueError)])
def test_disposable_compute_does_not_create_resources_without_an_offered_profile(runner, instance_type, error):
    peer = object.__new__(runner.AWSPeer)
    peer.ec2 = Mock()
    peer.ec2.describe_instance_type_offerings.return_value = {"InstanceTypeOfferings": []}
    with pytest.raises(error, match="instance type|not offered"):
        peer.provision({}, instance_type=instance_type)
    peer.ec2.create_vpc.assert_not_called()
    peer.ec2.run_instances.assert_not_called()


def test_cleanup_preserves_a_service_role_created_by_another_session(runner):
    peer = object.__new__(runner.AWSPeer)
    peer.role_description = "Disposable Sova direct cloud trial 123456789abc"
    peer.get_eice_role = lambda: {"RoleId": "different", "Description": "Another session"}
    peer.iam = SimpleNamespace(delete_service_linked_role=lambda **_: pytest.fail("Foreign IAM role deletion"))

    peer.remove_temporary_role(None)
    with pytest.raises(RuntimeError, match="replaced"):
        peer.remove_temporary_role("ours")


def test_cleanup_verifies_its_temporary_service_role_was_deleted(runner):
    peer = object.__new__(runner.AWSPeer)
    peer.role_description = "Disposable Sova direct cloud trial 123456789abc"
    roles = iter(({"RoleId": "ours", "Description": peer.role_description}, None))
    peer.get_eice_role = lambda: next(roles)
    peer.iam = SimpleNamespace(
        delete_service_linked_role=lambda **_: {"DeletionTaskId": "test-delete"},
        get_service_linked_role_deletion_status=lambda **_: {"Status": "SUCCEEDED"},
    )

    peer.remove_temporary_role("ours")



def test_cleanup_accepts_missing_deletion_task_only_with_role_absence(runner):
    class MissingRole(Exception):
        pass

    peer = object.__new__(runner.AWSPeer)
    peer.role_description = "Disposable Sova direct cloud trial 123456789abc"
    roles = iter(({"RoleId": "ours", "Description": peer.role_description}, None, None))
    peer.get_eice_role = lambda: next(roles)

    def missing_task(**_):
        raise MissingRole()

    peer.iam = SimpleNamespace(
        delete_service_linked_role=lambda **_: {"DeletionTaskId": "test-delete"},
        get_service_linked_role_deletion_status=missing_task,
        exceptions=SimpleNamespace(NoSuchEntityException=MissingRole),
    )

    peer.remove_temporary_role("ours")


def test_cleanup_rechecks_the_owned_inventory_when_a_volume_disappears(runner, monkeypatch):
    from botocore.exceptions import ClientError

    peer = object.__new__(runner.AWSPeer)
    empty = {kind: [] for kind in ("instance", "volume", "endpoint", "gateway", "subnet", "security_group", "vpc")}
    vpc_only = empty | {"vpc": ["owned-vpc"]}
    peer.inventory = Mock(side_effect=[vpc_only | {"volume": ["owned-volume"]}, vpc_only, vpc_only, empty])
    peer.ec2 = SimpleNamespace(
        delete_volume=Mock(side_effect=ClientError({"Error": {"Code": "InvalidVolume.NotFound"}}, "DeleteVolume")),
        delete_vpc=Mock(),
    )
    monkeypatch.setattr("aws_direct_trial.time.sleep", lambda _: None)
    assert peer.cleanup() == empty
    assert peer.inventory.call_count == 4
    peer.ec2.delete_volume.assert_called_once_with(VolumeId="owned-volume")
    peer.ec2.delete_vpc.assert_called_once_with(VpcId="owned-vpc")


def test_cleanup_leaves_a_volume_permission_error_visible(runner):
    from botocore.exceptions import ClientError

    peer = object.__new__(runner.AWSPeer)
    peer.inventory = Mock(return_value={"instance": [], "endpoint": [], "volume": ["owned-volume"]})
    error = ClientError({"Error": {"Code": "UnauthorizedOperation"}}, "DeleteVolume")
    peer.ec2 = SimpleNamespace(delete_volume=Mock(side_effect=error))
    with pytest.raises(ClientError) as caught:
        peer.cleanup()
    assert caught.value is error
    peer.inventory.assert_called_once()


def test_native_aws_access_key_is_retired_when_provider_cleanup_cannot_connect(runner, tmp_path):
    from aws_native_trial import _finish_trial

    key = tmp_path / "aws-ssh"
    key.touch(mode=0o600)
    path = tmp_path / "result.json"
    record = {"aws_cleanup_verified": True}

    def failed_connect():
        assert not key.exists()
        raise RuntimeError("Temporary provider outage")

    with pytest.raises(RuntimeError, match="provider outage"):
        _finish_trial(path, record, failed_connect)
    assert not key.exists()
    assert json.loads(path.read_text()) == record
    assert record["local_access_key_absent"] is True and record["aws_cleanup_verified"] is False


def test_native_aws_cleanup_runs_even_when_local_key_fails_ownership_check(runner, tmp_path):
    from aws_native_trial import _finish_trial

    key = tmp_path / "aws-ssh"
    key.mkdir()
    path = tmp_path / "result.json"
    record = {"temporary_role": False}
    peer = SimpleNamespace(cleanup=lambda: {"instance": [], "volume": []})
    with pytest.raises(RuntimeError, match="SSH key ownership"):
        _finish_trial(path, record, lambda: peer)
    assert key.is_dir()
    assert json.loads(path.read_text()) == record
    assert record["local_access_key_absent"] is False and record["aws_cleanup_verified"] is True


def test_gcp_publishes_its_dedicated_key_after_ssh_restarts(runner):
    from gcp_trial_source import GCP_BOOTSTRAP

    assert "/etc/ssh/ssh_host_sova_trial_ed25519_key" in GCP_BOOTSTRAP
    assert GCP_BOOTSTRAP.index("/usr/sbin/sshd -T") < GCP_BOOTSTRAP.index("systemctl restart ssh.service")
    assert GCP_BOOTSTRAP.index("systemctl is-active --quiet ssh.service") < GCP_BOOTSTRAP.index("SOVA_GCP_HOSTKEY")
    assert GCP_BOOTSTRAP.index("SOVA_GCP_HOSTKEY") < GCP_BOOTSTRAP.index("SOVA_GCP_PACKAGE_READY")


def test_gcp_does_not_select_among_conflicting_host_keys(runner, monkeypatch):
    gce = import_module("gcp_rke2_canary")
    source = SimpleNamespace(name="owned", run_id="123456789abc", resources=["instance"],
        describe=lambda _: {"id": "1024"}, owned=lambda *_: None)
    out = f"SOVA_GCP_PACKAGE_READY {source.run_id}\nSOVA_GCP_HOSTKEY {source.run_id} ssh-ed25519 dGVzdA==\n"
    other_key = f"SOVA_GCP_HOSTKEY {source.run_id} ssh-ed25519 dGVzdDE=\n"
    monkeypatch.setattr(gce, "execute", lambda *_, **__: (out + other_key).encode())

    with pytest.raises(RuntimeError, match="conflicting trial SSH host keys"):
        gce.source_host_key(source, {"instance_id": "1024"})


def test_aws_waits_through_early_non_ascii_console_output_until_the_owned_key(runner, monkeypatch):
    peer = object.__new__(runner.AWSPeer)
    peer.run_id = "123456789abc"
    peer.instances = lambda: [{"InstanceId": "owned-instance"}]
    peer.ready_endpoint = lambda endpoint: {"State": "create-complete"}
    expected = "ssh-ed25519 dGVzdGtleQ=="
    console = f"SOVA_GCP_PACKAGE_READY {peer.run_id}\nSOVA_GCP_HOSTKEY {peer.run_id} {expected}\n"
    peer.ec2 = SimpleNamespace(get_console_output=Mock(side_effect=[
        {"Output": None}, {"Output": "Boot in progress \ufffd\u2500"}, {"Output": "unexpected early text"},
        {"Output": console.replace(peer.run_id, "aabbccddeeff")}, {"Output": b64encode(console.encode()).decode()},
    ]))

    def wait(read, accept, *, seconds):
        assert seconds == 480
        for _ in range(4):
            assert not accept(read())
        return read()

    monkeypatch.setattr("aws_direct_trial.wait_for", wait)
    assert peer.host_key("owned-instance", "owned-endpoint") == expected
