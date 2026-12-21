from __future__ import annotations

import json
from pathlib import Path

from piphi_network_met_no.contract import CAPABILITIES, COMMANDS
from piphi_network_met_no.main import app
from piphi_network_met_no.provider import USER_AGENT
from piphi_network_met_no.settings import INTEGRATION_VERSION

ROOT = Path(__file__).parents[1]


def test_runtime_and_ledger_share_private_named_volume() -> None:
    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"]["container"]
    assert container["read_only"] is True
    assert container["volumes"] == [
        {"host": "piphi-network-met-no-data", "container": "/var/lib/piphi/met-no", "mode": "rw"}
    ]
    image = (ROOT / "Dockerfile").read_text().rsplit("FROM ", 1)[1]
    assert "VOLUME " not in image
    assert "install -d -m 0700 -o 10001 -g 10001 /var/lib/piphi/met-no" in image.split("USER ")[0]
    for key, filename in (
        ("PIPHI_MET_NO_STATE_PATH", "runtime.json"),
        ("PIPHI_AUTOMATION_LEDGER_PATH", "automation-actions.sqlite3"),
    ):
        path = container["environment"][key]
        assert path == f"/var/lib/piphi/met-no/{filename}"
        assert f"{key}={path}" in image


def test_contract_catalog_manifest_and_runtime_are_synchronized() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    implemented = {row["id"] for row in catalog["capabilities"] if row["status"] == "implemented"}
    excluded = {row["id"] for row in catalog["excluded"]}
    behaviors = json.loads((ROOT / "src/behaviors.json").read_text())
    behavior_actions = {action["id"] for device in behaviors["devices"] for action in device["actions"]}
    assert implemented == set(CAPABILITIES) == set(manifest["capabilities"])
    assert excluded.isdisjoint(manifest["capabilities"])
    assert set(COMMANDS) == set(manifest["commands"]) == behavior_actions == {"refresh"}
    assert manifest["metadata"] == {"generator": "piphi-network-create", "scaffold_version": "0.4.0", "preset": "cloud-polling-api", "domain": "cloud-api", "preset_summary": "Cloud API starter with vendor endpoint and token-oriented configuration."}


def test_runtime_routes_and_governance() -> None:
    routes = set(app.openapi()["paths"])
    assert {"/health", "/diagnostics", "/config", "/config/sync", "/deconfigure", "/ui-config", "/entities", "/state", "/events", "/command"} <= routes
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {"schema_version": 1, "publication_status": "draft", "rollout_percent": 0, "lifecycle_status": "active", "qualification": {"status": "unverified"}}
    container = manifest["runtime"]["linux"]["container"]
    assert container["read_only"] is True and container["privileged"] is False and container["cap_drop"] == ["ALL"]


def test_provider_identification_and_attribution_contract() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    readme = (ROOT / "README.md").read_text()

    assert USER_AGENT == f"piphi-network-met-no/{INTEGRATION_VERSION} https://github.com/PiPhi-io/piphi-apps"
    assert manifest["version"] == INTEGRATION_VERSION
    assert "Data from MET Norway" in readme
    assert "CC BY 4.0" in readme
    assert "No live-provider qualification is claimed" in readme
