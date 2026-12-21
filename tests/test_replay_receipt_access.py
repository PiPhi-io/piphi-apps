"""Offline publisher disclosures, including Core's install permission summary."""

import json
import os
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APPS = (
    "bacnet", "daikin-onecta", "dyson", "huawei-solar", "sonoff-lan",
    "tapo-cameras", "bambu-lab", "midea-ac-lan", "plex", "thinqconnect",
    "weatherxm", "camera-stream", "mikrotik-router", "pfsense", "i2c", "spi", "tp-link",
)


class ReplayReceiptAccess(unittest.TestCase):
    def test_publisher_discloses_required_receipt_storage(self):
        normalize = None
        if "PIPHI_CORE_ROOT" in os.environ:
            sys.path.insert(0, str(Path(os.environ["PIPHI_CORE_ROOT"]) / "src"))
            self.addCleanup(sys.path.pop, 0)
            from piphi_network_core.integrations.manifest_marketplace import (
                normalize_marketplace_metadata as normalize,
            )

        for name in APPS:
            with self.subTest(app=name):
                slug = "piphi-camera-stream" if name == "camera-stream" else f"piphi-network-{name}"
                root = ROOT / "apps/integrations" / slug
                package = json.loads((root / "piphi-app.json").read_bytes())["packages"][0]
                source = json.loads((root / package["manifest"]).read_bytes())
                market = normalize(source) if normalize else source.get("marketplace", {})
                rows = [r for r in market.get("access", []) if r["id"] == "persistent_data"]
                self.assertEqual(len(rows), 1)
                receipt = rows[0]
                self.assertIs(receipt["required"], True)
                self.assertIn("replay receipts", receipt["reason"].lower())
                if normalize:
                    self.assertTrue(market["access_declared"])
                    self.assertEqual(market["permissions"].count(receipt["label"]), 1)
