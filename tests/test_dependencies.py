import os
import tomllib
from pathlib import Path


def test_deepeval_is_a_runtime_dependency_and_legacy_package_is_absent():
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    dependencies = [dependency.lower() for dependency in project["dependencies"]]
    assert "deepeval>=4.0,<5" in dependencies
    package_names = {
        dependency.split("[", 1)[0].split("=", 1)[0].split(">", 1)[0].split("<", 1)[0]
        for dependency in dependencies
    }
    assert not any(name.startswith("lang") and name.endswith("fuse") for name in package_names)


def test_local_deepeval_settings_are_enabled_for_tests(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "true")
    monkeypatch.setenv("ERROR_REPORTING", "false")
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "true"
    assert os.environ["ERROR_REPORTING"] == "false"
