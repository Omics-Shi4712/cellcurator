import os

import pytest


@pytest.fixture(autouse=True)
def disable_deepeval_telemetry(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "true")
    monkeypatch.setenv("ERROR_REPORTING", "false")
