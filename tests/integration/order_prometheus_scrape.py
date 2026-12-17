"""Run the pinned Prometheus against one owned queue endpoint on Docker Desktop."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import ssl
import subprocess
import time
from uuid import uuid4

import httpx
from qualification_postgres import certificates

from sova.service.prometheus_samples import label_matchers


@contextmanager
def queue_prometheus(tmp_path, image, certificate, port, labels):
    if os.environ.get("DOCKER_CONTEXT") != "desktop-linux" or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Pinned local Docker Desktop Prometheus image required")
    owner = "sova-queue-prometheus-" + uuid4().hex
    label = "io.sova.fixture=" + owner
    mount = tmp_path / "prometheus-scrape"
    mount.mkdir(mode=0o700)
    for name in ("ca.pem", "client.pem", "client-key.pem"):
        (mount / name).touch(mode=0o600)
        copyfile(certificate / name, mount / name)
    query = tmp_path / "prometheus-query-tls"
    query.mkdir(mode=0o700)
    certificates(query)
    for name in ("ca.pem", "client.pem"):
        (query / name).chmod(0o600)
    for source, name in ((query / "ca.pem", "query-ca.pem"),
                         (query / "server/server.pem", "query-server.pem"),
                         (query / "server/server-key.pem", "query-server-key.pem")):
        (mount / name).touch(mode=0o600)
        copyfile(source, mount / name)
    (mount / "web.yml").write_text(json.dumps({"tls_server_config": {
        "cert_file": "/config/query-server.pem", "key_file": "/config/query-server-key.pem",
        "client_auth_type": "RequireAndVerifyClientCert", "client_ca_file": "/config/query-ca.pem",
        "min_version": "TLS12",
    }}))
    config = mount / "prometheus.yml"
    config.touch(mode=0o600)
    config.write_text(json.dumps({"scrape_configs": [{
        "job_name": "sova-order-intake", "scheme": "https", "metrics_path": "/metrics",
        "scrape_interval": "1s", "scrape_timeout": "1s", "sample_limit": 8, "body_size_limit": "16KB",
        "follow_redirects": False, "tls_config": {"ca_file": "/config/ca.pem", "cert_file": "/config/client.pem",
                                                "key_file": "/config/client-key.pem", "min_version": "TLS12"},
        "static_configs": [{"targets": [f"host.docker.internal:{port}"], "labels": labels}],
    }]}))
    config_digest = sha256(config.read_bytes()).hexdigest()

    def docker(*args, check=True):
        return subprocess.run(["docker", "--context", "desktop-linux", *args], capture_output=True,
                              text=True, check=check, timeout=15)

    try:
        uid, gid = os.getuid(), os.getgid()
        docker("run", "--detach", "--pull", "never", "--name", owner, "--label", label, "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--user", f"{uid}:{gid}", "--pids-limit", "40", "--memory", "240m",
               "--cpus", "0.5", "-p", "127.0.0.1::9090", "--mount", f"type=bind,src={mount},dst=/config,readonly",
               "--tmpfs", f"/metrics:rw,nosuid,nodev,noexec,size=64m,mode=0700,uid={uid},gid={gid}", image,
               "--config.file=/config/prometheus.yml", "--web.config.file=/config/web.yml", "--storage.tsdb.path=/metrics",
               "--storage.tsdb.retention.time=1h", "--query.timeout=3s", "--query.max-samples=1000")
        address = docker("port", owner, "9090/tcp").stdout.strip()
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
            raise RuntimeError("Prometheus query must only listen on the local fixture socket")
        context = ssl.create_default_context(cafile=str(query / "ca.pem"))
        context.load_cert_chain(query / "client.pem", query / "client-key.pem")
        backend = {"origin": "https://" + address, "ca_file": str(query / "ca.pem"),
                   "ca_sha256": sha256((query / "ca.pem").read_bytes()).hexdigest(),
                   "certificate_file": str(query / "client.pem"), "key_file": str(query / "client-key.pem")}
        with httpx.Client(base_url=backend["origin"], verify=context, trust_env=False, timeout=3) as client:
            def expect(metric, expected, *, matchers=None):
                scoped = label_matchers({"job": "sova-order-intake", **(matchers or {})})
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    try:
                        response = client.get("/api/v1/query", params={"query": f"{metric}{{{scoped}}}"})
                        if response.status_code == 200:
                            data = response.json()["data"]
                            samples = data["result"]
                            if data["resultType"] == "vector" and (
                                (expected is None and not samples)
                                or (len(samples) == 1 and samples[0]["value"][1] == expected)
                            ):
                                return
                    except httpx.TransportError:
                        pass
                    time.sleep(.15)
                raise AssertionError(f"Pinned Prometheus did not observe {metric}={expected}")

            def stop_queries():
                docker("stop", "--time", "2", owner)

            yield expect, backend, {"backend_image": image, "configuration_sha256": config_digest}, stop_queries
    finally:
        docker("rm", "-f", owner, check=False)
        if docker("ps", "-aq", "--filter", f"label={label}").stdout.strip():
            raise RuntimeError("Owned queue Prometheus container remains")


def record_queue_prometheus(evidence):
    output = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"]) / "queue-prometheus.json"
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(evidence, stream, sort_keys=True)
