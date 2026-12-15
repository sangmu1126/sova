"""Use standard Docker/Trivy to inspect a measured OCI build.

This does not suppress findings or deploy the image. A fresh vulnerability
database, archive hash and matching non-root loaded image are required.
The caller owns the supplied private artifact/cache directories.
"""

import argparse
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory


SEVERITIES = ("UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL")
_ALPINE = ("os-pkgs", "alpine")
_PYTHON = ("lang-pkgs", "python-pkg")
_REQUIRED_PACKAGE_GROUPS = {
    "app": {_ALPINE, _PYTHON},
    "db": {_ALPINE},
    "postgres": {_ALPINE},
    "proxy": {_ALPINE},
}


def _declared_platform(image):
    kind = image.get("kind")
    user = "70:70" if kind in ("db", "postgres") else "10001:10001"
    if (type(kind) is not str or kind not in _REQUIRED_PACKAGE_GROUPS or image.get("os") != "linux"
            or image.get("architecture") not in ("arm64", "amd64") or image.get("user") != user):
        raise ValueError("A supported Linux platform and explicit non-root image user are required")
    return image["os"], image["architecture"], user


def verify_canary_scan(image, archive, summary, raw_report, *, now):
    """Use the original scan and measured OCI bytes for canary preparation."""
    if hashlib.sha256(raw_report).hexdigest() != summary["scanner_report_sha256"]:
        raise ValueError("The original scanner report differs from its receipt")
    report = json.loads(raw_report)
    database = summary["vulnerability_db"]
    completed = datetime.fromisoformat(summary["observed_at"])
    collected = datetime.fromisoformat(report["CreatedAt"])
    updated = datetime.fromisoformat(database["UpdatedAt"])
    next_update = datetime.fromisoformat(database["NextUpdate"])
    if (not all(value.tzinfo is not None for value in (completed, collected, updated, next_update, now))
            or not updated <= collected <= completed <= now < min(next_update, collected + timedelta(hours=24))
            or summary.get("suppression_used") is not False):
        raise ValueError("Fresh unsuppressed exact-image scan required")
    actual = count_scanned_findings(image["kind"], report)
    if actual != summary["counts"] or any(actual.values()):
        raise ValueError("Image package findings differ from the accepted zero-finding summary")
    bind_config(image, report, archive)
    manifest = image["manifest_digest"]
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", manifest):
        raise ValueError("Explicit OCI manifest SHA-256 required")
    with tarfile.open(archive) as bundle:
        member = bundle.getmember("blobs/sha256/" + manifest[7:])
        if not member.isfile() or not 0 < member.size <= 1_048_576:
            raise ValueError("Bounded OCI manifest file required")
        with bundle.extractfile(member) as stream:
            document = stream.read(1_048_577)
    if len(document) > 1_048_576 or hashlib.sha256(document).hexdigest() != manifest[7:]:
        raise ValueError("OCI manifest bytes differ")
    if json.loads(document)["config"]["digest"] != image["config_digest"]:
        raise ValueError("Manifest config binding differs")


def count_scanned_findings(image_kind, scan):
    """Accept only the package coverage required by these fixed canaries."""
    try:
        expected = _REQUIRED_PACKAGE_GROUPS[image_kind]
        release = scan["Metadata"]["OS"]
        results = scan["Results"]
        if (type(scan["SchemaVersion"]) is not int or scan["SchemaVersion"] != 2
                or scan["ArtifactType"] != "container_image" or scan.get("Errors")
                or release["Family"] != "alpine" or release.get("EOSL")
                or not re.fullmatch(r"[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{1,3}", release["Name"])
                or not re.fullmatch(r"0\.[0-9]+\.[0-9]+", scan["Trivy"]["Version"])
                or type(results) is not list or not len(expected) <= len(results) <= 32):
            raise ValueError("Complete Alpine image scan required")
        groups = {}
        counts = dict.fromkeys(SEVERITIES, 0)
        for result in results:
            group = result["Class"], result["Type"]
            rows = result["Packages"]
            findings = result.get("Vulnerabilities", [])
            if (group not in expected or result.get("ExperimentalModifiedFindings")
                    or type(rows) is not list or not 1 <= len(rows) <= 4096
                    or type(findings) is not list or len(findings) > 2048):
                raise ValueError("Complete scanner package and finding lists required")
            packages = set()
            for package in rows:
                name, version = package["Name"], package["Version"]
                if (not all(type(value) is str and 0 < len(value) <= 512 for value in (name, version))
                        or package.get("Epoch") or package.get("Release")):
                    raise ValueError("Unknown installed-package representation")
                packages.add((name, version))
            seen = groups.setdefault(group, set())
            if len(packages) != len(rows) or seen & packages:
                raise ValueError("Repeated package identity in image scan")
            seen.update(packages)
            for finding in findings:
                advisory, severity = finding["VulnerabilityID"], finding["Severity"]
                if (type(advisory) is not str or not 0 < len(advisory) <= 512 or severity not in counts
                        or (finding["PkgName"], finding["InstalledVersion"]) not in packages):
                    raise ValueError("Finding severity or installed package cannot be verified")
                counts[severity] += 1
        if groups.keys() != expected:
            raise ValueError("Required package coverage is absent from the image scan")
        return counts
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Invalid image scanner report") from None


def bind_config(image, scan, archive):
    """Docker's OCI backend may report manifest ID rather than config ID.

    Verify the actual OCI config blob and the scanner's uncompressed layer
    identities instead of pretending those two IDs must be identical.
    """
    config_digest = image["config_digest"]
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", config_digest):
        raise ValueError("Explicit OCI config SHA-256 required")
    with tarfile.open(archive) as tar:
        member = tar.getmember("blobs/sha256/" + config_digest[7:])
        if not member.isfile() or not 0 < member.size <= 1_048_576:
            raise ValueError("Bounded OCI config blob required")
        with tar.extractfile(member) as stream:
            raw = stream.read(1_048_577)
    if "sha256:" + hashlib.sha256(raw).hexdigest() != image["config_digest"]:
        raise ValueError("OCI config blob differs from the measured build")
    config = json.loads(raw)
    if (config.get("os"), config.get("architecture"), config.get("config", {}).get("User")) != _declared_platform(image):
        raise ValueError("OCI config operating system, architecture or non-root user differs from the build receipt")
    metadata = scan.get("Metadata", {})
    if (
        metadata.get("ImageID")
        not in {image["manifest_digest"], image["config_digest"]}
        or metadata.get("DiffIDs") != config.get("rootfs", {}).get("diff_ids")
        or not metadata.get("DiffIDs")
    ):
        raise ValueError("Scanner runtime identity/layers differ from the built config")
    return {
        "config_digest": image["config_digest"],
        "scanner_image_id": metadata["ImageID"],
        "diff_ids_verified": len(metadata["DiffIDs"]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("image", "trivy", "cache"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument(
        "--derive-output",
        type=Path,
        help="New receipt directory for binding an existing raw scan; preserve every old byte",
    )
    a = p.parse_args()
    a.image = a.image.resolve(strict=True)
    a.trivy = a.trivy.resolve(strict=True)
    a.cache = a.cache.resolve(strict=True)
    os.umask(0o077)
    metadata_path = a.cache / "db/metadata.json"
    metadata = json.loads(metadata_path.read_text())
    now = datetime.now(UTC)
    if (
        not datetime.fromisoformat(metadata["UpdatedAt"].replace("Z", "+00:00"))
        <= now
        < datetime.fromisoformat(metadata["NextUpdate"].replace("Z", "+00:00"))
    ):
        raise ValueError("Current vulnerability database required")
    image = json.loads((a.image / "image.json").read_text())
    platform = _declared_platform(image)
    if a.derive_output:
        scan = json.loads((a.image / "scan.json").read_text())
        with (a.image / "canary.oci.tar").open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != image["archive_sha256"]:
                raise ValueError("Existing built archive changed")
        binding = bind_config(image, scan, a.image / "canary.oci.tar")
        old = json.loads((a.image / "scan-summary.json").read_text())
        if (
            old["manifest_digest"] != image["manifest_digest"]
            or old["preflight"] != "PASS"
            or any(old["counts"].values())
        ):
            raise ValueError("Do not derive a passing receipt from a blocked image")
        counts = count_scanned_findings(image["kind"], scan)
        if any(counts.values()):
            raise ValueError("Actual raw scan must have zero findings")
        a.derive_output.mkdir(mode=0o700, exist_ok=False)
        for name in ("image.json", "canary.oci.tar", "scan.json"):
            os.link(a.image / name, a.derive_output / name)
        summary = {
            **old,
            "counts": counts,
            "config_digest": binding["config_digest"],
            "config_binding": binding,
            "derived_from_summary_sha256": hashlib.sha256(
                (a.image / "scan-summary.json").read_bytes()
            ).hexdigest(),
            "derived_at": datetime.now(UTC).isoformat(),
            "new_scan_performed": False,
            "vulnerability_db_observed_at_derivation": metadata,
            "vulnerability_db_metadata_sha256_at_derivation": hashlib.sha256(
                metadata_path.read_bytes()
            ).hexdigest(),
        }
        (a.derive_output / "scan-summary.json").write_text(
            json.dumps(summary, indent=2) + "\n"
        )
        print(
            json.dumps(
                {
                    "derived_config_binding": binding,
                    "old_receipts_preserved": True,
                    "new_scan_performed": False,
                }
            )
        )
        return
    if any(
        (a.image / name).exists()
        for name in ("scan.json", "scan-summary.json", "scan.log")
    ):
        raise ValueError(
            "Preserve previous scan results; use a new measured build directory"
        )
    with (a.image / "canary.oci.tar").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != image["archive_sha256"]:
            raise ValueError("Built archive changed")
    subprocess.run(
        ["docker", "load", "--input", str(a.image / "canary.oci.tar")],
        capture_output=True,
        check=True,
        timeout=120,
    )
    observed = json.loads(
        subprocess.check_output(
            ["docker", "image", "inspect", image["manifest_digest"]], timeout=30
        )
    )[0]
    if (observed["Os"], observed["Architecture"], observed["Config"]["User"]) != platform:
        raise ValueError(
            "Loaded operating system, architecture or non-root user differs from the measured artifact"
        )
    scan_command = [
        str(a.trivy),
        "image",
        "--image-src",
        "docker",
        "--cache-dir",
        str(a.cache),
        "--skip-db-update",
        "--skip-java-db-update",
        "--offline-scan",
        "--skip-version-check",
        "--disable-telemetry",
        "--scanners",
        "vuln",
        "--severity",
        "UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL",
        "--ignore-unfixed=false",
        "--ignorefile",
        "/dev/null",
        "--list-all-pkgs",
        "--parallel",
        "1",
        "--format",
        "json",
        "--output",
        str(a.image / "scan.json"),
        image["manifest_digest"],
    ]
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRIVY_")}
    env["GOMAXPROCS"] = "1"
    with TemporaryDirectory(prefix="sova-offline-scan-") as scratch:
        result = subprocess.run(scan_command, env=env, cwd=scratch, capture_output=True, timeout=180)
    (a.image / "scan.log").write_bytes(result.stderr)
    result.check_returncode()
    scan = json.loads((a.image / "scan.json").read_text())
    binding = bind_config(image, scan, a.image / "canary.oci.tar")
    counts = count_scanned_findings(image["kind"], scan)
    finding_count = sum(counts.values())
    summary = {
        "manifest_digest": image["manifest_digest"],
        "config_digest": binding["config_digest"],
        "config_binding": binding,
        "counts": counts,
        "preflight": "BLOCK" if finding_count else "PASS",
        "observed_at": datetime.now(UTC).isoformat(),
        "vulnerability_db": metadata,
        "vulnerability_db_metadata_sha256": hashlib.sha256(
            metadata_path.read_bytes()
        ).hexdigest(),
        "scanner_sha256": hashlib.sha256(a.trivy.read_bytes()).hexdigest(),
        "scanner_report_sha256": hashlib.sha256(
            (a.image / "scan.json").read_bytes()
        ).hexdigest(),
        "suppression_used": False,
        "deployed": False,
    }
    (a.image / "scan-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(
        json.dumps(
            {
                "manifest": image["manifest_digest"],
                "findings": finding_count,
                "preflight": summary["preflight"],
            }
        )
    )


if __name__ == "__main__":
    main()
