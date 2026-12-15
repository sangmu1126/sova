from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from sova.adapters.linux_vm_runtime import BACKEND, LinuxVmOciRuntime
from sova.domain.capability_catalog import EnvironmentProfile
from sova.domain.contracts import ContractError


@pytest.fixture
def registration():
    now = datetime(2026, 12, 5, tzinfo=UTC)
    profile = EnvironmentProfile(
        "test-vm", 1, "on_prem", BACKEND, "postgresql",
        "customer-owned", "app-private-bridge", "arm64", (("docker", "29.9.2"),),
    )
    document = {
        "version": 1, "tenant_id": "tenant", "application_id": "orders",
        "environment_id": "test-vm", "profile_digest": profile.fingerprint,
        "image_id": "sha256:" + "1" * 64, "network_id": "2" * 64,
        "daemon_id": "test-engine", "socket": "/run/docker.sock",
        "host_port": 8443, "container_port": 8080, "health_path": "/healthz",
        "config_volume": None, "expires_at": (now + timedelta(minutes=10)).isoformat(),
    }
    return document, profile, lambda: now


@pytest.mark.parametrize("changes", [
    {"socket": "ssh://elsewhere"}, {"image_id": "repo:latest"}, {"network_id": "shared"},
    {"health_path": "http://other"}, {"environment_id": "different-vm"},
    {"host_port": False}, {"config_volume": "/srv/../etc"}, {"profile_digest": "b" * 64},
])
def test_registration_refuses_implicit_or_mismatched_inputs(registration, changes):
    document, profile, clock = registration
    with pytest.raises(ContractError):
        LinuxVmOciRuntime(document | changes, profile, clock=clock)


def test_cannot_use_kubernetes_profile_even_with_matching_fingerprint(registration):
    document, profile, clock = registration
    profile = replace(profile, compute_backend="rke2-linux-vm")
    with pytest.raises(ContractError, match="Linux VM OCI profile"):
        LinuxVmOciRuntime(document | {"profile_digest": profile.fingerprint}, profile, clock=clock)


def test_renewal_keeps_ownership_but_change_does_not(registration):
    document, profile, clock = registration
    runtime = LinuxVmOciRuntime(document, profile, clock=clock)
    renewed = LinuxVmOciRuntime(
        document | {"expires_at": (clock() + timedelta(minutes=20)).isoformat()},
        profile, clock=clock,
    )
    updated = LinuxVmOciRuntime(document | {"host_port": 9443}, profile, clock=clock)
    assert runtime.name == renewed.name == updated.name
    assert runtime.labels == renewed.labels
    assert runtime.labels != updated.labels


def test_expiry_holds_before_runtime_contact(registration):
    document, profile, clock = registration
    runtime = LinuxVmOciRuntime(document, profile, clock=lambda: clock() + timedelta(hours=1))
    with pytest.raises(ContractError, match="expired"):
        runtime.prepare()


@pytest.mark.parametrize("case", ["valid", "wrong-preloaded", "missing-preloaded", "wrong-created", "missing-created"])
def test_vm_starts_only_the_registered_platform_manifest(registration, monkeypatch, case):
    document, profile, clock = registration
    manifest = "sha256:" + "3" * 64
    profile = replace(profile, versions=(*profile.versions, ("oci-image", document["image_id"]),
                                         ("oci-manifest", manifest)))
    runtime = LinuxVmOciRuntime(document | {"profile_digest": profile.fingerprint}, profile, clock=clock)
    assert runtime.manifest == manifest
    with pytest.raises(ContractError, match="distinct runtime manifest"):
        invalid = replace(profile, versions=(*profile.versions[:-1], ("oci-manifest", document["image_id"])))
        LinuxVmOciRuntime(document | {"profile_digest": invalid.fingerprint}, invalid, clock=clock)
    descriptor = {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": manifest}
    image = {"Id": manifest, "Os": "linux", "Architecture": "arm64", "Config": {}, "Descriptor": descriptor}
    identity = "4" * 64
    observed = {
        "Id": identity, "Name": "/" + runtime.name, "Image": document["image_id"],
        "ImageManifestDescriptor": descriptor, "State": {"Status": "created", "Running": False},
        "Config": {"Labels": runtime.labels, "User": "10001:10001"},
        "HostConfig": {"ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"], "PidsLimit": 64,
                       "Memory": 256 * 1024 * 1024, "NanoCpus": 10**9, "SecurityOpt": ["no-new-privileges"],
                       "IpcMode": "private", "CgroupnsMode": "private",
                       "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=16m"},
                       "PortBindings": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8443"}]},
                       "NetworkMode": "owned-net", "RestartPolicy": {"Name": "no"}},
        "NetworkSettings": {"Networks": {}},
    }
    changed_descriptor = descriptor | {"digest": document["image_id"]}
    if case.endswith("preloaded"):
        image["Descriptor"] = changed_descriptor if case.startswith("wrong") else None
    if case.endswith("created"):
        observed["ImageManifestDescriptor"] = changed_descriptor if case.startswith("wrong") else None
    calls = []

    def inspect(*args):
        if args[0] == "image":
            assert args == ("image", "inspect", "--platform", "linux/arm64", document["image_id"])
            return image
        assert args == ("container", "inspect", identity)
        return observed

    def docker(*args):
        calls.append(args)
        return identity

    monkeypatch.setattr(runtime, "_host_and_network", lambda: "owned-net")
    monkeypatch.setattr(runtime, "_container", lambda: None)
    monkeypatch.setattr(runtime, "_document", inspect)
    monkeypatch.setattr(runtime, "_docker", docker)
    monkeypatch.setattr(runtime, "inspect", lambda: {"observed": True})
    if case == "valid":
        assert runtime.prepare() == {"observed": True}
        assert calls[0][-1] == document["image_id"] and "--platform" in calls[0]
        assert calls[0][calls[0].index("--ipc") + 1] == "private"
        assert calls[0][calls[0].index("--cgroupns") + 1] == "private"
        assert calls[1] == ("container", "start", identity)
    else:
        with pytest.raises(ContractError, match="platform manifest is missing or differs"):
            runtime.prepare()
        assert len(calls) == int(case.endswith("created"))
        assert all(args[:2] != ("container", "start") for args in calls)


@pytest.mark.parametrize("changed", [
    {"PidMode": "host"}, {"IpcMode": "shareable"}, {"CgroupnsMode": "host"}, {"CgroupnsMode": None},
    {"SecurityOpt": ["no-new-privileges", "seccomp=unconfined"]},
    {"GroupAdd": ["10"]}, {"Devices": [{"PathOnHost": "/dev/example"}]},
    {"Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=16m", "/etc": "rw"}},
    {"Tmpfs": {"/tmp": "rw,nosuid,nodev,size=16m"}},
    {"Tmpfs": {"/tmp": None}},
])
def test_an_existing_container_with_an_unenrolled_runtime_boundary_is_not_started(registration, monkeypatch, changed):
    document, profile, clock = registration
    runtime = LinuxVmOciRuntime(document, profile, clock=clock)
    observed = {
        "Id": "4" * 64, "Name": "/" + runtime.name, "Image": document["image_id"],
        "State": {"Status": "created", "Running": False},
        "Config": {"Labels": runtime.labels, "User": "10001:10001"},
        "HostConfig": {"SecurityOpt": ["no-new-privileges"], "IpcMode": "private", "CgroupnsMode": "private",
                       "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=16m"},
                       **changed},
        "NetworkSettings": {"Networks": {}},
    }
    monkeypatch.setattr(runtime, "_host_and_network", lambda: "owned-net")
    monkeypatch.setattr(runtime, "_container", lambda: observed)
    monkeypatch.setattr(runtime, "_image_config", lambda: {})
    monkeypatch.setattr(runtime, "_docker", lambda *_: pytest.fail("An unqualified container was changed"))
    with pytest.raises(ContractError, match="VM workload isolation"):
        runtime.prepare()


@pytest.mark.parametrize("changed, reason", [
    ({"Entrypoint": ["different-program"]}, "process"),
    ({"Cmd": ["different-argument"]}, "process"),
    ({"Env": ["APPLICATION_MODE=other"]}, "process"),
    ({"WorkingDir": "/different-working-directory"}, "process"),
    ({"Healthcheck": {"Test": ["NONE"]}}, "health"),
])
def test_matching_image_id_does_not_authorize_runtime_process_overrides(registration, monkeypatch, changed, reason):
    document, profile, clock = registration
    runtime = LinuxVmOciRuntime(document, profile, clock=clock)
    image_config = {"Entrypoint": ["order"], "Cmd": ["serve"], "Env": ["APPLICATION_MODE=test"],
                    "WorkingDir": "/app", "Healthcheck": {"Test": ["CMD", "health"]}}
    observed = {
        "Id": "4" * 64, "Name": "/" + runtime.name, "Image": document["image_id"],
        "State": {"Status": "created", "Running": False}, "HostConfig": {},
        "Config": {**image_config, "Labels": runtime.labels, **changed},
        "NetworkSettings": {"Networks": {}},
    }
    monkeypatch.setattr(runtime, "_host_and_network", lambda: "owned-net")
    monkeypatch.setattr(runtime, "_container", lambda: observed)
    monkeypatch.setattr(runtime, "_image_config", lambda: image_config)
    monkeypatch.setattr(runtime, "_docker", lambda *_: pytest.fail("An unqualified container was changed"))
    with pytest.raises(ContractError, match=f"image {reason} settings differ"):
        runtime.prepare()


@pytest.mark.parametrize("alteration, expected", [
    ("wrong_version", "version differs"), ("wrong_owner", "application-owned"),
    ("masquerade", "application-owned"), ("unsafe_volume", "configuration volume"),
])
def test_engine_readback_rejects_mismatched_runtime_or_dependency(
    registration, monkeypatch, alteration, expected
):
    document, profile, clock = registration
    runtime = LinuxVmOciRuntime(document | {"config_volume": "owned-config"}, profile, clock=clock)
    network = {"Id": document["network_id"], "Driver": "bridge", "Scope": "local",
               "Internal": False, "EnableIPv6": False,
               "Name": "owned-net", "Options": {"com.docker.network.bridge.enable_ip_masquerade": "false"},
               "Labels": dict(runtime.labels)}
    info = {"ID": document["daemon_id"], "OSType": "linux", "Architecture": "aarch64",
            "ServerVersion": "29.9.2"}
    volume = {"Name": "owned-config", "Scope": "local", "Driver": "local",
              "Options": None, "Labels": dict(runtime.labels)}
    if alteration == "wrong_version":
        info["ServerVersion"] = "29.9.3"
    elif alteration == "wrong_owner":
        network["Labels"]["io.sova.application_id"] = "other"
    elif alteration == "masquerade":
        network["Options"]["com.docker.network.bridge.enable_ip_masquerade"] = "true"
    else:
        volume["Options"] = {"type": "none", "device": "/unrelated", "o": "bind"}

    def read(*args):
        return {"info": info, "network": network, "volume": volume}[args[0]]

    monkeypatch.setattr(runtime, "_document", read)
    with pytest.raises(ContractError, match=expected):
        runtime.inspect()
