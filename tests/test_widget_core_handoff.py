"""Run the real widget consumers when the Core checkout is available."""

import io
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CORE = Path(os.environ.get("PIPHI_CORE_ROOT", ROOT.parent / "PiPhi-Network-Core"))


@unittest.skipUnless(CORE.is_dir() or "PIPHI_CORE_ROOT" in os.environ, "requires a Core checkout")
class WidgetCoreHandoffTests(unittest.TestCase):
    def test_signed_builds_survive_core_admission_and_reject_changed_bytes(self):
        with patch.object(sys, "path", [str(CORE / "src/piphi_network_core"), *sys.path]):
            from integrations.contract_json import decode_contract
            from widgets.artifact_store import (
                WidgetArtifactError,
                install_verified_archive,
                verify_manifest_signature,
            )
            from widgets.package_contract import InstalledWidgetPackageManifest

            for integration in ("airthings", "solaredge"):
                with self.subTest(integration=integration), tempfile.TemporaryDirectory() as tmp:
                    app = ROOT / "apps/integrations" / f"piphi-network-{integration}"
                    build = runpy.run_path(str(app / "scripts/build_experience.py"))["build"]
                    log = io.StringIO()
                    with redirect_stdout(log):
                        archive, sidecar = build(
                            Path(tmp) / "dist", check=True, env_name="UNUSED", key_id="test-key"
                        )
                    key = log.getvalue().split("publisher_public_key=")[1].strip()
                    manifest = InstalledWidgetPackageManifest.model_validate(decode_contract(sidecar.read_bytes()))
                    verify_manifest_signature(manifest, key)
                    data = archive.read_bytes()
                    store = Path(tmp) / "store"
                    installed = install_verified_archive(manifest, data, root=store)
                    self.assertTrue((installed / "READY").is_file())
                    with self.assertRaisesRegex(WidgetArtifactError, "digest"):
                        install_verified_archive(manifest, data[:-1] + bytes([data[-1] ^ 1]), root=store)
