"""Launch and verify owned Linux order-client processes, without cloud credentials."""

import json
import os
import re
import subprocess
from urllib.parse import urlsplit


_LABEL = "io.sova.intake.load_owner"


def _docker():
    if os.environ.get("DOCKER_CONTEXT") != "desktop-linux":
        raise RuntimeError("Owned Linux intake qualification requires local Docker Desktop")
    return ["docker", "--context", "desktop-linux"]


def _scope(owner):
    if not re.fullmatch(r"sova-intake-linux-[a-f0-9]{24}", owner):
        raise ValueError("An exact run-owned Linux intake identifier is required")
    return _LABEL + "=" + owner


def client_command(*, owner, image, shard, directory, repo, security):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("A pinned local Linux runtime image is required")
    return [*_docker(), "run", "--rm", "--interactive", "--pull", "never", "--init",
            "--name", f"{owner}-{shard}", "--label", _scope(owner), "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
            "--pids-limit", "32", "--memory", "192m", "--cpus", "1", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTHONPATH=/code:/security", "--mount", f"type=bind,src={directory},dst=/intake-events",
            "--mount", f"type=bind,src={repo / 'src'},dst=/code,readonly",
            "--mount", f"type=bind,src={security},dst=/security,readonly", "--mount",
            f"type=bind,src={repo / 'tests/qualification_intake_client.py'},dst=/client.py,readonly",
            "--entrypoint", "python", image, "/client.py"]


def linux_client_input(body):
    entry = urlsplit(body["entry"])
    if (entry.scheme, entry.hostname, entry.username, entry.path, entry.query, entry.fragment) != (
            "https", "127.0.0.1", None, "", "", "") or not entry.port:
        raise ValueError("Only the owned loopback intake gateway can be tested")
    return body | {"entry": f"https://host.docker.internal:{entry.port}",
                   "ca_file": "/intake-events/intake-ca.pem", "events_directory": "/intake-events",
                   "schedule_clock": "linux-container"}


def linux_start(ready_files):
    samples = [json.loads(file.read_text()) for file in ready_files]
    if not samples or any(type(sample) is not dict or set(sample) != {"clock_domain", "recorded_monotonic_ns"}
                          or not re.fullmatch("[a-f0-9]{64}", sample.get("clock_domain", ""))
                          or type(sample.get("recorded_monotonic_ns")) is not int
                          or sample["recorded_monotonic_ns"] <= 0 for sample in samples):
        raise RuntimeError("Every Linux client must report an exact local monotonic clock sample")
    if len({sample["clock_domain"] for sample in samples}) != 1:
        raise RuntimeError("The independent Linux clients do not share a monotonic clock domain")
    return max(sample["recorded_monotonic_ns"] for sample in samples) / 1e9 + 1


def remove_owned_intake_load(owner):
    docker, selector = _docker(), f"label={_scope(owner)}"

    def containers():
        result = subprocess.run([*docker, "ps", "-aq", "--no-trunc", "--filter", selector], check=True,
                                capture_output=True, text=True, timeout=15)
        return [value for value in result.stdout.splitlines() if value]

    observed = containers()
    for container in observed:
        if not re.fullmatch("[a-f0-9]{64}", container):
            raise RuntimeError("Unexpected Docker container identifier")
        subprocess.run([*docker, "rm", "-f", container], capture_output=True, timeout=15)
    if containers():
        raise RuntimeError("An owned Linux order client is still present")
    return len(observed)
