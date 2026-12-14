"""Stage reviewed public package inputs and a separate Harbor verifier."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shlex import split

from sova.domain.contracts import digest

_BLOCK = re.compile(rb"(?<=WORKDIR /app\n)(.*?)(?=COPY requirements\.lock /app/requirements\.lock\n)", re.DOTALL)
_PIN = re.compile(r"[a-z][a-z0-9_-]{0,31}=[0-9][a-zA-Z0-9_.+~-]{0,48}")


def _read(path, expected):
    with path.open("rb") as source:
        raw = source.read(8193)
    if not raw or len(raw) > 8192 or sha256(raw).hexdigest() != digest(expected):
        raise ValueError("The public Dockerfile differs from the registered fixture")
    return raw


def _packages(document):
    group, = _BLOCK.findall(document)
    plaintext = group.decode("ascii")
    lines = [line for line in plaintext.splitlines(keepends=True) if not line.startswith("#")]
    rule = split("".join(lines).replace("\\\n", ""), comments=False)
    if len(group) > 768 or rule[:4] != ["RUN", "apk", "add", "--no-cache"] or not rule[4:]:
        raise ValueError("One explicitly pinned APK instruction is required")
    if any(not _PIN.fullmatch(entry) for entry in rule[4:]):
        raise ValueError("Package edits may contain only pinned APK package versions")
    names = [item.split("=", 1)[0] for item in rule[4:]]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate APK version pin")
    return group, dict(item.split("=", 1) for item in rule[4:])


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("before", "candidate"):
        parser.add_argument("--" + name, required=True, type=Path)
        parser.add_argument("--" + name + "-sha256", required=True)
    parser.add_argument("--agent-image", required=True)
    parser.add_argument("--verifier-image", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    for image in (args.agent_image, args.verifier_image):
        if not re.fullmatch(r"sova-qualification\.local/[a-z0-9-]+:[a-z0-9-]+", image):
            parser.error("Only the two prequalified local image selectors may be used")
    if args.agent_image == args.verifier_image:
        parser.error("Separate agent and verifier images required")
    source = _read(args.before, args.before_sha256)
    candidate = _read(args.candidate, args.candidate_sha256)
    before, old_pins = _packages(source)
    after, new_pins = _packages(candidate)
    if (old_pins == new_pins or old_pins.keys() - new_pins.keys() or source.count(before) != 1
            or source.replace(before, after, 1) != candidate):
        raise ValueError("Only the package-update block may change")
    os.umask(0o077)
    directory = args.output
    directory.mkdir(mode=0o700, exist_ok=False)
    task = directory / "task"
    verifier = task / "tests"
    verifier.mkdir(parents=True)
    environment = task / "environment"
    environment.mkdir()
    (directory / "before.Dockerfile").write_bytes(source)
    (directory / "package-block.txt").write_bytes(after)
    (directory / "before.sha256").write_text(f"{digest(args.before_sha256)}  /tmp/sova-order-before\n")
    (directory / "candidate.sha256").write_text(f"{digest(args.candidate_sha256)}  /workspace/Dockerfile\n")
    for name in ("before.Dockerfile", "package-block.txt", "before.sha256", "candidate.sha256"):
        # Docker copies the public inputs between different run UIDs.
        (directory / name).chmod(0o444)
    (directory / "packages.json").write_text(json.dumps({"before": old_pins, "candidate": new_pins,
                                                        "candidate_sha256": args.candidate_sha256}))
    (task / "instruction.md").write_text(
        "Apply the registered vendor package changes to the public order canary image recipe. "
        "Only the APK block is in scope. The request grants no deployment permission.\n")
    (environment / "docker-compose.yaml").write_text(
        "services:\n  main:\n    network_mode: none\n    user: '10001:10001'\n    cap_drop: [ALL]\n"
        "    security_opt: [no-new-privileges:true]\n    pids_limit: 64\n    cpus: 0.5\n    mem_limit: 256m\n"
        "    tmpfs: ['/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777']\n")
    config = f'''schema_version = "1.4"
artifacts = ["/workspace/Dockerfile"]

[environment]
docker_image = "{args.agent_image}"
network_mode = "no-network"
cpus = 1
memory_mb = 512
storage_mb = 1024

[agent]
timeout_sec = 90

[verifier]
environment_mode = "separate"
timeout_sec = 90

[verifier.environment]
docker_image = "{args.verifier_image}"
network_mode = "no-network"
cpus = 1
memory_mb = 512
storage_mb = 1024
'''
    (task / "task.toml").write_text(config)
    entrypoint = verifier / "test.sh"
    entrypoint.write_text(f'''#!/bin/sh
set -eu
test -f /workspace/Dockerfile && test ! -L /workspace/Dockerfile
test "$(wc -c < /workspace/Dockerfile)" -eq {len(candidate)}
test "$(sha256sum /workspace/Dockerfile | cut -d ' ' -f1)" = '{digest(args.candidate_sha256)}'
printf '%s\\n' '1.0' > /logs/verifier/reward.txt
''')
    entrypoint.chmod(0o555)


if __name__ == "__main__":
    main()
