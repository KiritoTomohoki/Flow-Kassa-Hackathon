import os

import pytest


@pytest.fixture(autouse=True)
def offline_env(monkeypatch):
    """Tests never reach a real model or the test shop, whatever the shell exports."""
    for k in list(os.environ):
        if k.startswith(("FLOW_LLM_", "YOOKASSA_", "FLOW_PAYMENT")) or k in (
            "FLOW_AGENT",
            "FLOW_GATEWAY",
            "FLOW_DB",
        ):
            monkeypatch.delenv(k, raising=False)
