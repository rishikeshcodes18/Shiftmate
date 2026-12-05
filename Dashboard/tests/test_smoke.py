import importlib
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("module", ["backend", "backend.evaluator"])
def test_backend_packages_import(module):
    importlib.import_module(module)


def test_config_parses():
    config = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    assert config["architectures"]
    for arch in config["architectures"]:
        assert arch["name"]
        assert arch["base_url"]
        assert arch["type"] in {"arch", "baseline"}
    assert config["pause_on_escalation"] is False


@pytest.mark.parametrize("filename", ["shift_events.ndjson", "employee_questions.ndjson"])
def test_dataset_parses_as_ndjson(filename):
    lines = (ROOT / "data" / filename).read_text(encoding="utf-8").splitlines()
    assert lines
    for line in lines:
        item = json.loads(line)
        for field in ("author", "timestamp", "text"):
            assert isinstance(item[field], str) and item[field]
