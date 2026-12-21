from __future__ import annotations

import json
from pathlib import Path

from piphi_network_nut.contract import CAPABILITIES, COMMANDS, REQUIRED_ENDPOINTS
from piphi_network_nut.main import app

ROOT = Path(__file__).parents[1]


def test_read_only_image_has_private_durable_state_mount() -> None:
    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"]["container"]
    assert container["read_only"] is True
    assert container["volumes"] == [{"host": "piphi-network-nut-data", "container": "/data", "mode": "rw"}]
    assert container["environment"]["PIPHI_NUT_STATE_PATH"] == "/data/nut-state.json"
    image = (ROOT / "Dockerfile").read_text().rsplit("FROM ", 1)[1]
    assert "install -d -m 0700 -o 65532 -g 65532 /data" in image.split("USER ")[0]


def test_runtime_implements_exact_read_only_contract() -> None:
    routes = set(app.openapi()["paths"])
    for path in ["/health", "/diagnostics", "/discover", "/config", "/config/sync", "/deconfigure", "/deconfigure/{config_id}", "/ui-config", "/entities", "/state", "/contract", "/events", "/command"]:
        assert path in routes
    assert not any("example" in path for path in routes)
    assert REQUIRED_ENDPOINTS == ["health", "entities", "command", "config", "ui_config"]
    assert COMMANDS == {}


def test_catalog_manifest_and_runtime_agree() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    implemented = {output for row in catalog["entries"] if row["status"] == "implemented" for output in row.get("outputs", [])}
    assert implemented <= CAPABILITIES.keys() == manifest["capabilities"].keys()
    assert manifest["commands"] == {}
    assert all(row["status"] != "implemented" for row in catalog["entries"] if row["kind"] in {"action", "administration", "infrastructure"})


def test_release_contract_is_exact() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["version"] == "0.1.2"
    assert manifest["image"] == "ghcr.io/piphi-io/piphi-network-nut:0.1.2"
    assert manifest["runtime"]["linux"]["container"]["read_only"] is True
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {"schema_version": 1, "publication_status": "draft", "rollout_percent": 0, "lifecycle_status": "active", "qualification": {"status": "unverified"}}
    assert "ENV PIPHI_NUT_STATE_PATH=/data/nut-state.json" in (ROOT / "Dockerfile").read_text()
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "USER 65532:65532" in dockerfile
    assert "linux/amd64" not in dockerfile
