import base64
from hashlib import sha256
import json
from unittest.mock import Mock

import platform_exit_support as fixture


def test_new_workload_proves_rotation_without_exposing_the_secret_in_arguments(monkeypatch):
    value = "disposable-synthetic-fixture-credential"
    monkeypatch.setattr(fixture.secrets, "token_urlsafe", lambda _: value)
    kubectl = Mock(side_effect=("", "", "", "orders-v2", "match\n"))
    monkeypatch.setattr(fixture, "kubectl", kubectl)
    operations = fixture.customer_operations(context="kind-own", namespace="test", secret="orders-api", key="api-key",
        db_exec=None, admin_dsn=None, target_db=None, app_connect=None, keycloak=None, realm=None, issuer=None,
        user=None, password=None)

    passed, receipt = operations["deploy_with_rotated_secret"]()

    assert passed and receipt == {"new_version_running": True, "new_version_has_rotated_secret": True}
    patch, deployment, _, _, probe = kubectl.call_args_list
    encoded = base64.b64encode(value.encode()).decode()
    assert patch.args[-1] == "--patch-file=/dev/stdin"
    assert json.loads(patch.kwargs["stdin"]) == {"data": {"api-key": encoded}}
    assert json.loads(deployment.kwargs["stdin"])["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    assert probe.kwargs["stdin"] == sha256(value.encode()).hexdigest() + "\n"
    assert "printenv" not in probe.args
    assert all(value not in arg and encoded not in arg for call in kubectl.call_args_list for arg in call.args)
