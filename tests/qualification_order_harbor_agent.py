"""Apply one pre-authorized package edit to the public order canary in Harbor."""

from base64 import b64encode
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
        public_inputs = {"SOVA_ORDER_SOURCE": "before.Dockerfile", "SOVA_ORDER_EDIT": "package-block.txt",
                         "SOVA_ORDER_BEFORE_SHA": "before.sha256", "SOVA_ORDER_AFTER_SHA": "candidate.sha256"}
        inputs = {}
        for key, name in public_inputs.items():
            with (plan / name).open("rb") as resource:
                content = resource.read(8193)
            if not 0 < len(content) <= 8192:
                raise RuntimeError("The public sandbox input exceeds its bound")
            inputs[key] = b64encode(content).decode()
        result = await environment.exec(
            """set -euC
            umask 022
            printf '%s' "$SOVA_ORDER_SOURCE" | base64 -d >/tmp/sova-order-before
            printf '%s' "$SOVA_ORDER_EDIT" | base64 -d >/tmp/sova-order-edit
            printf '%s' "$SOVA_ORDER_BEFORE_SHA" | base64 -d >/tmp/sova-order-before.sha256
            printf '%s' "$SOVA_ORDER_AFTER_SHA" | base64 -d >/tmp/sova-order-candidate.sha256
            sha256sum -c /tmp/sova-order-before.sha256
            test "$(wc -c </tmp/sova-order-before)" -le 8192
            test "$(wc -c </tmp/sova-order-edit)" -le 768
            awk 'NR==FNR { block=block $0 ORS; next }
              $0=="WORKDIR /app" { print; printf "%s",block; package=1; next }
              $0=="COPY requirements.lock /app/requirements.lock" { package=0 }
              !package { print }' /tmp/sova-order-edit /tmp/sova-order-before >/workspace/Dockerfile
            sha256sum -c /tmp/sova-order-candidate.sha256""",
            env=inputs, timeout_sec=12, user="10001:10001",
        )
        if result.return_code != 0:
            detail = (result.stderr or result.stdout or "unreported").strip()[-384:]
            raise RuntimeError(f"The guest did not produce the verified package edit ({result.return_code}): {detail}")
        context.metadata = {"selection_sha256": observed, "operator_authorized_production": False}
