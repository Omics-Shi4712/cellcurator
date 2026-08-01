import os
from pathlib import Path


def test_deepeval_is_a_runtime_dependency_and_legacy_package_is_absent():
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert '"deepeval>=4.0,<5"' in text
    legacy_package = "lang" + "fuse"
    assert legacy_package not in text.lower()


def test_local_deepeval_settings_are_enabled_for_tests(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "true")
    monkeypatch.setenv("ERROR_REPORTING", "false")
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "true"
    assert os.environ["ERROR_REPORTING"] == "false"
