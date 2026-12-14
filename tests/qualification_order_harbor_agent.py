"""Apply one pre-authorized package edit to the public order canary in Harbor."""

import hashlib
import json
import os
from pathlib import Path

from harbor.agents.base import BaseAgent

from sova.adapters.kubernetes.https import private_text


class OrderPackageAgent(BaseAgent):
    @staticmethod
    def name():
        return "sova-order-package-update"

    def version(self):
        return "1"

    async def setup(self, environment):
        result = await environment.exec(
            """set -eu
            test "$(id -u)" = 10001
            grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
            grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
            test ! -e /var/run/docker.sock
            test -z "${AWS_ACCESS_KEY_ID:-}${AZURE_OPENAI_API_KEY:-}${OPENAI_API_KEY:-}${VLLM_API_KEY:-}"
            test -z "$(ip -4 route)"
            if nc -w 1 192.0.2.1 443 </dev/null; then exit 1; fi""",
            timeout_sec=12, user="10001:10001",
        )
        if result.return_code != 0:
            raise RuntimeError("Owned order patch guest failed its isolation controls")

    async def run(self, instruction, environment, context):
        plan = Path(os.environ["SOVA_ORDER_HARBOR_INPUT"])
        raw = private_text(plan / "selection.json", limit=2048)
        decision = json.loads(raw)
        observed = hashlib.sha256(raw.encode()).hexdigest()
        if (observed != os.environ["SOVA_ORDER_SELECTION_SHA256"]
                or decision.get("decision") != "upgrade" or decision.get("public_fixture") != "order-canary"
                or decision.get("authorizes_execution") is not False):
            raise RuntimeError("The local decision does not select the registered package update")
        files = {"before.Dockerfile": "/tmp/sova-order-before", "package-block.txt": "/tmp/sova-order-edit",
                 "before.sha256": "/tmp/sova-order-before.sha256", "candidate.sha256": "/tmp/sova-order-candidate.sha256"}
        for local, guest in files.items():
            await environment.upload_file(plan / local, guest)
        result = await environment.exec(
            """set -euC
            umask 022
            sha256sum -c /tmp/sova-order-before.sha256
            test "$(wc -c </tmp/sova-order-before)" -le 8192
            test "$(wc -c </tmp/sova-order-edit)" -le 768
            awk 'NR==FNR { block=block $0 ORS; next }
              $0=="WORKDIR /app" { print; printf "%s",block; package=1; next }
              $0=="COPY requirements.lock /app/requirements.lock" { package=0 }
              !package { print }' /tmp/sova-order-edit /tmp/sova-order-before >/workspace/Dockerfile
            sha256sum -c /tmp/sova-order-candidate.sha256""",
            timeout_sec=12, user="10001:10001",
        )
        if result.return_code != 0:
            raise RuntimeError(f"The guest did not produce the verified package edit ({result.return_code})")
        context.metadata = {"selection_sha256": observed, "operator_authorized_production": False}
