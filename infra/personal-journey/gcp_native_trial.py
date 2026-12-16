"""Bounded, disposable personal Compute Engine source for the Linux browser journey."""

from argparse import ArgumentParser
from contextlib import contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import signal
from uuid import uuid4

from gcp_rke2_canary import TENANT, ReplicationPublisher, TrialConfig, gce
from gcp_trial_source import GCE_IMAGE, NATIVE_TRIAL_SCOPE as SCOPE, PROJECT, ZONE, Source, cloud, save
from sova.adapters.kubernetes.https import private_text
from workspace_source_orders import DATABASES, ROLE, prepare_workspace_orders, retire_workspace_access_key


def _reconcile(peer, record):
    remaining = peer.cleanup()
    record["gcp_cleanup_verified"] = not any(remaining.values())
    if not record["gcp_cleanup_verified"]:
        raise RuntimeError("GCP scoped inventory remains after cleanup")


def _finish_trial(path, peer, record):
    record["gcp_cleanup_verified"] = False
    record["local_access_key_absent"] = False
    try:
        try:
            record["local_access_key_absent"] = retire_workspace_access_key(path.parent / "source-ssh")
        finally:
            _reconcile(peer, record)
    finally:
        record["completed_at"] = datetime.now(UTC).isoformat()
        save(path, record)


def _interrupted(signum, _frame):
    raise KeyboardInterrupt(f"Trial interrupted by signal {signum}")


def inspect_gcp_order_source(peer):
    peer.preflight()
    image = cloud("compute", "images", "describe", GCE_IMAGE, project="debian-cloud")
    if (image.get("name"), image.get("status"), image.get("architecture")) != (GCE_IMAGE, "READY", "X86_64"):
        raise RuntimeError("Pinned Compute Engine Debian image differs")
    return GCE_IMAGE


@contextmanager
def gcp_order_source(directory, *, run, tenant, token, side="source", publisher=None, replication_trial=False):
    if (tenant != TENANT or side not in DATABASES or (replication_trial and side != "source") or (publisher is not None
            and (side != "target" or not isinstance(publisher, ReplicationPublisher) or publisher.database != DATABASES["source"]))):
        raise ValueError("Personal GCP fixture requires its own registered tenant, side and scoped publisher")
    directory = Path(directory).absolute()
    directory.mkdir(mode=0o700, exist_ok=False)
    path = directory / "result.json"
    peer = Source(directory, uuid4().hex[:12], direct=True, personal_read_quota=True)
    record = {"scope": SCOPE, "run_id": peer.run_id, "gcp_project": PROJECT, "gcp_zone": ZONE,
              "provisioning_started": False, "gcp_cleanup_verified": False,
              "started_at": datetime.now(UTC).isoformat()}
    save(path, record)
    image = inspect_gcp_order_source(peer)
    config = TrialConfig(directory, peer.run_id, scope=SCOPE)
    config.name, config.application, config.token = run, "orders", token
    config.replication_trial = replication_trial
    config.workspace_publisher = publisher
    config.app, config.names["src" if side == "source" else "tgt"] = ROLE, DATABASES[side]
    config.roles = {ROLE: config.roles[next(iter(config.roles))]}
    previous = {sig: signal.signal(sig, _interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        record["provisioning_started"] = True
        save(path, record)
        peer.provision(image)
        instance = json.loads((directory / "status.json").read_text())
        if (instance["phase"], instance["project"], instance["zone"], instance["run_id"]) != (
            "INSTANCE_READY", PROJECT, ZONE, peer.run_id,
        ):
            raise RuntimeError("The fresh Compute Engine instance does not match the approved fixture")
        record["instance"] = instance["instance_id"]
        save(path, record)
        with gce(config, instance, side=side, source=peer):
            prepare_workspace_orders(config, side)
            record[f"gcp_{side}_ready"] = True
            save(path, record)
            print("GCP: private TLS app and database available", flush=True)
            yield config, record
    finally:
        for sig in previous:
            signal.signal(sig, signal.SIG_IGN)
        try:
            _finish_trial(path, peer, record)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        print(f"GCP: scoped cleanup verified={record['gcp_cleanup_verified']}", flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cleanup-only", type=Path, required=True)
    directory = Path(os.path.abspath(parser.parse_args().cleanup_only))
    if (directory.resolve(strict=True) != directory or directory.stat().st_uid != os.geteuid()
            or directory.stat().st_mode & 0o077 or not directory.is_dir()):
        raise ValueError("Cleanup requires the run owner's private directory")
    path = directory / "result.json"
    record = json.loads(private_text(path, limit=65536))
    if (record.get("scope"), record.get("gcp_project"), record.get("gcp_zone"), record.get("provisioning_started")) != (
        SCOPE, PROJECT, ZONE, True,
    ):
        raise ValueError("Exact private GCP source receipt required")
    os.umask(0o077)
    _finish_trial(path, Source(directory, record["run_id"], direct=True), record)
    print(json.dumps({field: record[field] for field in ("gcp_cleanup_verified", "local_access_key_absent")}))


if __name__ == "__main__":
    main()
