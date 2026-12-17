import json
import sys

import pytest
import uvicorn

from sova.qualification import order_intake_observer


@pytest.mark.parametrize("projection", [{}, {"require_metrics_projection": False}, {"require_metrics_projection": "true"}])
def test_deployed_observer_refuses_unrestricted_configuration(tmp_path, monkeypatch, capsys, projection):
    config = tmp_path / "observer.json"
    config.touch(mode=0o600)
    config.write_text(json.dumps({"tenant": "tenant", "run": "run", "intake": {}, **projection}))
    monkeypatch.setattr(sys, "argv", ["observer", "--serve", "--require-metrics-projection", "--config", str(config),
                                     "--cert-file", "server.pem", "--key-file", "key.pem", "--client-ca-file", "ca.pem"])

    def unexpected_listener(*args, **kwargs):
        pytest.fail("The observer reached the HTTPS listener without a projection requirement")

    monkeypatch.setattr(uvicorn, "run", unexpected_listener)
    with pytest.raises(SystemExit) as exit_status:
        order_intake_observer.main()
    assert exit_status.value.code == 2
    assert "requires require_metrics_projection=true" in capsys.readouterr().err
