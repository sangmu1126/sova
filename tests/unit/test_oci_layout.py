import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from sova.adapters.sandbox.harbor import review_exported_harbor_candidate
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.sandbox import SandboxRequest
from sova.adapters.sandbox.oci_image import image_identity, image_index_identity
from sova.adapters.sandbox.trivy_image import (
    project_alpine_python_scan, project_debian_python_scan, project_go_scan, verify_scratch_go_scan,
)
from sova.interfaces import security_image_scan
from sova_security.domain.assessment import AssetInventory, Component, Coverage, ScannerProfile, Severity


@pytest.fixture
def layout(tmp_path):
    hashes = tmp_path / "blobs/sha256"
    hashes.mkdir(parents=True)

    def write(kind, value):
        encoded = value if isinstance(value, bytes) else json.dumps(value).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        (hashes / digest).write_bytes(encoded)
        return {"mediaType": "application/vnd.oci.image." + kind, "size": len(encoded), "digest": "sha256:" + digest}

    layer = write("layer.v1.tar+gzip", b"fixture-layer-content")
    config = write("config.v1+json", {"os": "linux", "architecture": "arm64",
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "1" * 64]}})
    manifest = write("manifest.v1+json", {"schemaVersion": 2, "config": config, "layers": [layer]})
    (tmp_path / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    (tmp_path / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [manifest]}))
    return manifest, config, hashes / layer["digest"].split(":")[1]


def test_oci_identity_is_the_manifest_digest_and_binds_the_image_blobs(tmp_path, layout):
    manifest, config, layer = layout
    found = image_identity(tmp_path, architecture="arm64")
    assert found["manifest_digest"] == manifest["digest"]
    assert found["config_digest"] == config["digest"] != found["manifest_digest"]
    with pytest.raises(ContractError, match="platform"):
        image_identity(tmp_path, architecture="amd64")
    layer.write_bytes(b"Fixture-layer-content")
    with pytest.raises(ContractError, match="digest differs"):
        image_identity(tmp_path, architecture="arm64")


def test_oci_identity_refuses_a_symlink_and_an_ambiguous_index(tmp_path, layout):
    manifest, _, layer = layout
    copy = layer.with_name("untampered")
    layer.rename(copy)
    layer.symlink_to(copy)
    with pytest.raises(ContractError, match="unavailable"):
        image_identity(tmp_path, architecture="arm64")
    (tmp_path / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [manifest, manifest]}))
    with pytest.raises(ContractError, match="One platform"):
        image_identity(tmp_path, architecture="arm64")


def write_multi_platform_index(tmp_path, layout, case="registered"):
    arm, _, layer = layout

    def write(kind, value):
        encoded = json.dumps(value).encode()
        fingerprint = hashlib.sha256(encoded).hexdigest()
        (layer.parent / fingerprint).write_bytes(encoded)
        return {"mediaType": "application/vnd.oci.image." + kind, "size": len(encoded), "digest": "sha256:" + fingerprint}

    arm_manifest = json.loads((layer.parent / arm["digest"][7:]).read_bytes())
    amd_config = write("config.v1+json", {"os": "linux", "architecture": "arm64" if case == "misdeclared-platform" else "amd64",
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "2" * 64]}})
    amd = write("manifest.v1+json", arm_manifest | {"config": amd_config})
    amd_layout = {"os": "linux", "architecture": "arm64" if case == "duplicate-architecture" else "amd64"}
    if case == "wrong-variant":
        amd_layout["variant"] = "v4"
    manifests = [arm | {"platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}}, amd | {"platform": amd_layout}]
    if case == "artifact":
        manifests[-1]["artifactType"] = "application/example"
    parent = write("index.v1+json", {"schemaVersion": 2, "manifests": manifests})
    (tmp_path / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [parent]}))
    platforms = {"arm64": arm["digest"], "amd64": amd["digest"]}
    if case == "unregistered":
        platforms["amd64"] = "sha256:" + "c" * 64
    index_digest = "sha256:" + "d" * 64 if case == "different-index" else parent["digest"]
    return index_digest, platforms, amd_config


@pytest.mark.parametrize("case", ["registered", "unregistered", "duplicate-architecture", "wrong-variant",
                                   "artifact", "misdeclared-platform", "different-index"])
def test_oci_index_binds_every_platform_to_the_registered_child_manifest(tmp_path, layout, case):
    _, _, layer = layout
    index_digest, platforms, amd_config = write_multi_platform_index(tmp_path, layout, case)
    if case != "registered":
        with pytest.raises(ContractError):
            image_index_identity(tmp_path, index_digest=index_digest, platforms=platforms)
        return

    report = image_index_identity(tmp_path, index_digest=index_digest, platforms=platforms)
    assert report["index_digest"] == index_digest and report["authorizes_execution"] is False
    assert {arch: child["manifest_digest"] for arch, child in report["platforms"].items()} == platforms
    assert report["platforms"]["amd64"]["config_digest"] == amd_config["digest"]
    with pytest.raises(ContractError, match="descriptor"):
        image_identity(tmp_path, architecture="arm64")
    layer.write_bytes(b"Fixture-layer-content")
    with pytest.raises(ContractError, match="digest differs"):
        image_index_identity(tmp_path, index_digest=index_digest, platforms=platforms)


@pytest.mark.parametrize("replace_directory", [False, True])
def test_scanner_publication_stays_in_the_original_directory(tmp_path, monkeypatch, replace_directory):
    output_dir, moved = tmp_path / "output", tmp_path / "moved"
    output_dir.mkdir(mode=0o700)
    now = datetime.now(UTC)
    registration = tmp_path / "scan-registration.json"
    item = {"file": str(registration), "sha256": "a" * 64}
    registration.write_text(json.dumps({
        "layout": str(tmp_path), "architecture": "arm64", "manifest_digest": "sha256:" + "b" * 64,
        "debian_version": "13.1", "sbom": item, "report": item, "database": item | {"metadata": item},
        "profile": {"scanner_id": "scanner", "scanner_version": "0.76.2", "database_digest": "a" * 64,
                    "include_all_packages": True, "ignore_unfixed": False, "suppressions_enabled": False,
                    "severities": [value.value for value in Severity]},
        "inventory": {"scope": {"tenant_id": "team", "application_id": "app", "environment_id": "env",
                                "resource_id": "web"},
                      "resource_revision": "revision", "source_digest": "d" * 64, "configuration_digest": "e" * 64,
                      "collector_id": "observer", "coverage": Coverage.PARTIAL.value,
                      "observed_at": now.isoformat(), "valid_until": (now + timedelta(minutes=1)).isoformat()},
    }))
    registration.chmod(0o600)
    monkeypatch.setattr(security_image_scan, "_read_pinned", lambda *args, **kwargs: b"{}")
    monkeypatch.setattr(security_image_scan, "_database_pin", lambda spec: "a" * 64)
    monkeypatch.setattr(security_image_scan, "cyclone_inventory", lambda *args, **kwargs: object())

    def verified_projection(*args, **kwargs):
        if replace_directory:
            output_dir.rename(moved)
            output_dir.mkdir(mode=0o700)
        return SimpleNamespace(valid_until=now + timedelta(minutes=1), fingerprint="f" * 64,
                               document={"scope": "run-owned-scanner-output"})

    args = SimpleNamespace(scan_version_field="debian_version", registration=str(registration),
                           output=str(output_dir / "scan.json"), scan_project=verified_projection)
    if replace_directory:
        with pytest.raises(ContractError, match="Scanner directory changed"):
            security_image_scan.run(args, now)
        assert list(output_dir.iterdir()) == list(moved.iterdir()) == []
    else:
        assert security_image_scan.run(args, now) == 0
        artifact = output_dir / "scan.json"
        assert json.loads(artifact.read_text()) == {"scope": "run-owned-scanner-output"}
        assert artifact.stat().st_mode & 0o777 == 0o600
        with pytest.raises(FileExistsError):
            security_image_scan.run(args, now)


@pytest.mark.parametrize("indexed", [False, True])
def test_harbor_candidate_cannot_use_the_container_config_as_its_image_digest(tmp_path, layout, now, indexed):
    manifest, config, _ = layout
    registered = now - timedelta(seconds=10)
    finished = now - timedelta(seconds=1)
    request = SandboxRequest(ResourceScope("tenant", "app", "env", "workload"), "rehearsal", "1" * 64,
        "2" * 64, "agent@sha256:" + "3" * 64, "verify@sha256:" + "4" * 64, 30, now + timedelta(seconds=30))
    task_checksum = "5" * 64
    patch = b"fixed test label"
    result = json.dumps({"schema_version": 1, "task_checksum": task_checksum, "exception_info": None,
        "reward_valid": True, "verifier_environment_mode": "separate", "config": {"verifier": {"disable": False}},
        "verifier_result": {"rewards": {"reward": 1}}, "started_at": registered.isoformat(),
        "finished_at": finished.isoformat()}).encode()
    inputs = {"image_layout": tmp_path, "architecture": "arm64", "task_checksum": task_checksum,
              "result_bytes": result, "expected_result_digest": hashlib.sha256(result).hexdigest(),
              "patch_bytes": patch, "verified_patch_digest": hashlib.sha256(patch).hexdigest(),
              "registered_at": registered, "now": now}
    if indexed:
        index_digest, platforms, _ = write_multi_platform_index(tmp_path, layout)
        inputs |= {"index_digest": index_digest, "platform_manifests": platforms}
    report = review_exported_harbor_candidate(request, candidate_image_digest=manifest["digest"][7:], **inputs)
    assert report.image_digest == manifest["digest"][7:]
    with pytest.raises(ContractError, match="OCI manifest differs"):
        review_exported_harbor_candidate(request, candidate_image_digest=config["digest"][7:], **inputs)
    if indexed:
        assert report.image_architecture == "arm64" and report.image_index_digest == index_digest[7:]
        assert report.document["image_index_digest"] != report.document["image_digest"]
        for wrong in (index_digest, platforms["amd64"]):
            with pytest.raises(ContractError, match="OCI manifest differs"):
                review_exported_harbor_candidate(request, candidate_image_digest=wrong[7:], **inputs)
    else:
        assert "image_index_digest" not in report.document


@pytest.mark.parametrize("case", ["good", "finding", "different-layer", "no-stdlib", "different-image", "expired-db"])
def test_trivy_scan_is_current_and_covers_the_exact_oci_binary(tmp_path, layout, now, case):
    manifest, config, _ = layout
    metadata = {"ImageID": config["digest"], "DiffIDs": ["sha256:" + "1" * 64]}
    stdlib = {"Name": "stdlib", "Version": "v1.27.4"}
    doc = {"SchemaVersion": 2, "CreatedAt": now.isoformat(), "Trivy": {"Version": "0.76.2"},
           "ArtifactType": "container_image", "Metadata": metadata, "Results": [{"Target": "server",
                            "Class": "lang-pkgs", "Type": "gobinary", "Packages": [stdlib]}]}
    expires = now + timedelta(days=1) if case != "expired-db" else now
    db = {"Version": 2, "UpdatedAt": (now - timedelta(hours=1)).isoformat(), "NextUpdate": expires.isoformat()}
    if case == "finding":
        doc["Results"][0]["Vulnerabilities"] = [{"Severity": "HIGH"}]
    if case == "no-stdlib":
        stdlib["Name"] = "irrelevant"
    if case == "different-layer":
        metadata["DiffIDs"] = ["sha256:" + "2" * 64]
    if case == "different-image":
        metadata["ImageID"] = "sha256:" + "3" * 64
    report = json.dumps(doc).encode()
    database = json.dumps(db).encode()
    def verify():
        return verify_scratch_go_scan(tmp_path, architecture="arm64", manifest_digest=manifest["digest"],
            binary="server", go_version="v1.27.4", now=now, report=report,
            report_digest=hashlib.sha256(report).hexdigest(), database_metadata=database,
            database_digest=hashlib.sha256(database).hexdigest())
    if case in ("good", "finding"):
        result = verify()
        assert result["result"] == ("pass" if case == "good" else "fail") and result["authorizes_execution"] is False
        assert result["counts"]["HIGH"] == (1 if case == "finding" else 0)
    else:
        with pytest.raises(ContractError):
            verify()


def test_scanner_advisories_require_registered_go_packages_and_keep_coverage(tmp_path, layout, now):
    manifest, config, _ = layout
    scope = ResourceScope("tenant", "app", "source", "go-binary")
    until = now + timedelta(minutes=5)
    inventory = AssetInventory(
        scope, "revision-one", "1" * 64, manifest["digest"][7:], "2" * 64, "3" * 64, "collector", Coverage.PARTIAL,
        (Component("standard-library", "stdlib", "v1.27.0", "go"),), now - timedelta(seconds=1), until,
    )
    profile = ScannerProfile("trivy", "0.76.2", "a" * 64, True, False, False, tuple(Severity))
    finding = {"VulnerabilityID": "TEST-ADVISORY", "PkgName": "stdlib", "InstalledVersion": "v1.27.0",
               "Severity": "HIGH", "FixedVersion": "1.27.4"}
    row = {"Target": "server", "Class": "lang-pkgs", "Type": "gobinary",
           "Packages": [{"Name": "stdlib", "Version": "v1.27.0"}], "Vulnerabilities": [finding]}
    document = {"SchemaVersion": 2, "CreatedAt": now.isoformat(), "Trivy": {"Version": "0.76.2"},
                "ArtifactType": "container_image", "Metadata": {
                    "ImageID": config["digest"], "DiffIDs": ["sha256:" + "1" * 64],
                }, "Results": [row]}
    database = json.dumps({"Version": 2, "UpdatedAt": (now - timedelta(hours=1)).isoformat(),
                           "NextUpdate": (now + timedelta(days=1)).isoformat()}).encode()

    def project(*, database_content=profile.database_digest):
        raw = json.dumps(document).encode()
        return project_go_scan(tmp_path, inventory=inventory, profile=profile, database_content_sha256=database_content,
            architecture="arm64", manifest_digest=manifest["digest"], binary="server", go_version="v1.27.0", now=now,
            report=raw, report_digest=hashlib.sha256(raw).hexdigest(), database_metadata=database,
            database_digest=hashlib.sha256(database).hexdigest())

    scan = project()
    assert scan.coverage == Coverage.PARTIAL and scan.valid_until == until
    assert scan.findings[0].component_id == "standard-library"
    assert scan.findings[0].advisory_id == "TEST-ADVISORY" and scan.findings[0].severity == Severity.HIGH
    with pytest.raises(ContractError, match="registered image or scanner"):
        project(database_content="b" * 64)
    finding["InstalledVersion"] = "v1.27.4"
    with pytest.raises(ContractError, match="findings do not match"):
        project()


@pytest.mark.parametrize("family", ["debian", "alpine"])
@pytest.mark.parametrize("case", ["good", "pypi-alias", "pypi-duplicate", "pypi-version", "missing-python",
                                  "changed-epoch", "foreign-finding", "suppressed", "foreign-os"])
def test_layered_scan_requires_exact_os_and_application_package_evidence(tmp_path, layout, now, family, case):
    manifest, config, _ = layout
    if family == "debian":
        system, release, installed = "deb", "13.7", "1:2.0-3"
        package = {"Name": "system-library", "Version": "2.0", "Epoch": 1, "Release": "3"}
        projector = project_debian_python_scan
    else:
        system, release, installed = "apk", "3.24.4", "2.0-r3"
        package = {"Name": "system-library", "Version": installed}
        projector = project_alpine_python_scan
    inventory = AssetInventory(
        ResourceScope("tenant", "app", "source", "image"), "revision-one", "1" * 64, manifest["digest"][7:],
        "2" * 64, "3" * 64, "collector", Coverage.PARTIAL,
        (Component("system-runtime", "system-library", installed, system), Component("python-lib", "library-core", "1.0", "pypi")),
        now - timedelta(seconds=1), now + timedelta(minutes=2),
    )
    profile = ScannerProfile("trivy", "0.76.2", "a" * 64, True, False, case == "suppressed", tuple(Severity))
    finding = {"VulnerabilityID": "TEST-FINDING", "PkgName": "system-library", "InstalledVersion": installed, "Severity": "UNKNOWN"}
    result_family = "unregistered" if case == "foreign-os" else family
    results = [{"Target": "fixture", "Class": "os-pkgs", "Type": result_family, "Packages": [package], "Vulnerabilities": [finding]},
               {"Target": "Python", "Class": "lang-pkgs", "Type": "python-pkg",
                "Packages": [{"Name": "library-core", "Version": "1.0"}]}]
    if case == "pypi-alias":
        results[1]["Packages"][0]["Name"] = "Library__Core"
        results[1]["Vulnerabilities"] = [{"VulnerabilityID": "PYTHON-FINDING", "PkgName": "library.core",
                                          "InstalledVersion": "1.0", "Severity": "HIGH"}]
    if case == "pypi-duplicate":
        results[1]["Packages"].append({"Name": "library_core", "Version": "1.0"})
    if case == "pypi-version":
        results[1]["Packages"][0] = {"Name": "Library__Core", "Version": "1.1"}
    if case == "missing-python":
        results.pop()
    if case == "changed-epoch":
        package["Epoch"] = 2
    if case == "foreign-finding":
        finding["PkgName"] = "library-core"
    document = {"SchemaVersion": 2, "CreatedAt": now.isoformat(), "Trivy": {"Version": "0.76.2"},
                "ArtifactType": "container_image", "Metadata": {"ImageID": config["digest"],
                    "DiffIDs": ["sha256:" + "1" * 64], "OS": {"Family": family, "Name": release}}, "Results": results}
    database = json.dumps({"Version": 2, "UpdatedAt": (now - timedelta(hours=1)).isoformat(),
                           "NextUpdate": (now + timedelta(days=1)).isoformat()}).encode()
    report = json.dumps(document).encode()

    def project():
        return projector(tmp_path, inventory=inventory, profile=profile,
            database_content_sha256=profile.database_digest, architecture="arm64", **{f"{family}_version": release},
            manifest_digest=manifest["digest"], report=report, report_digest=hashlib.sha256(report).hexdigest(),
            database_metadata=database, database_digest=hashlib.sha256(database).hexdigest(), now=now)

    if case in ("good", "pypi-alias"):
        result = project()
        assert result.coverage == Coverage.PARTIAL and result.valid_until == inventory.valid_until
        expected = {"system-runtime": Severity.UNKNOWN}
        if case == "pypi-alias":
            expected["python-lib"] = Severity.HIGH
        assert {item.component_id: item.severity for item in result.findings} == expected
    else:
        with pytest.raises(ContractError):
            project()
