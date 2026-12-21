"""Publisher disclosures for writable app volumes across the package catalog."""

import json
import os
import sys
import unittest
from pathlib import Path


APPS = Path(__file__).resolve().parents[1] / "apps"
STORAGE_IDS = {"persistent_data", "persistent_storage", "persistent_action_ledger"}


class DurableMountAccess(unittest.TestCase):
    def test_writable_volumes_disclose_storage_to_installers(self):
        enrich = None
        if "PIPHI_CORE_ROOT" in os.environ:
            sys.path.insert(0, str(Path(os.environ["PIPHI_CORE_ROOT"]) / "src/piphi_network_core"))
            self.addCleanup(sys.path.pop, 0)
            from integrations.catalog_enrichment import enrich_catalog_marketplace_metadata as enrich

        checked = set()
        for descriptor in APPS.glob("*/*/piphi-app.json"):
            for package in json.loads(descriptor.read_bytes())["packages"]:
                if package["type"] not in {"integration", "platform_service"}:
                    continue
                path = descriptor.parent / package["manifest"]
                manifest = json.loads(path.read_bytes())
                for platform, runtime in manifest.get("runtime", {}).items():
                    if not isinstance(runtime, dict):
                        continue
                    for volume in runtime.get("container", {}).get("volumes", []):
                        if volume.get("read_only") or volume.get("mode", "rw") == "ro":
                            continue
                        checked.add(package["type"])
                        with self.subTest(app=package["id"], platform=platform, mount=volume["container"]):
                            access = manifest.get("marketplace", {}).get("access", [])
                            storage = [row for row in access if row["id"] in STORAGE_IDS]
                            self.assertTrue(storage, "Writable volume needs a storage disclosure")
                            for row in storage:
                                self.assertIs(row["required"], True)
                                self.assertTrue(row["reason"].strip())
                                self.assertTrue(row["label"].strip())
                                if enrich:
                                    market = enrich(manifest)
                                    self.assertEqual(market["permissions_source"], "publisher")
                                    self.assertIn(row, market["access"])
                                    self.assertIn(row["label"], market["permissions"])
        self.assertEqual(checked, {"integration", "platform_service"})
