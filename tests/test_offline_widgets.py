"""Exercise the standalone widget sources against the real Core checkout."""

import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps/widgets"
CORE = Path(os.environ.get("PIPHI_CORE_ROOT", ROOT.parent / "PiPhi-Network-Core"))


@unittest.skipUnless(CORE.is_dir() or "PIPHI_CORE_ROOT" in os.environ, "requires Core")
class OfflineWidgets(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()):
            self.build = runpy.run_path(str(ROOT / "scripts/offline_widgets.py"))["build"]

    def test_rejects_bad_sources_without_emitting_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "app"
            original = APPS / "piphi-widget-awair-air-quality"
            shutil.copytree(original / "assets", app / "assets")
            package = json.loads((original / "piphi-app.json").read_bytes())["packages"][0]
            path = app / package["manifest"]
            output = Path(tmp) / "out"
            for change, reason in (
                ({"artifact": {}}, "unsealed"),
                ({"runtime_contract": {"version": True, "port_binding": "not_applicable"}}, "runtime"),
                ({"entry": "../secret.mjs"}, "path|entry"),
                ({"entry": "assets/missing.mjs"}, "missing"),
                ({"version": "9.9.9"}, "mismatch"),
                ({"identity": None}, "identity"),
            ):
                with self.subTest(change=change):
                    document = json.loads((original / path.name).read_bytes())
                    if "entry" in change:
                        document["widgets"][0].update(change)
                    elif "version" in change:
                        document["identity"].update(change)
                    else:
                        document.update(change)
                    path.write_text(json.dumps(document), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, reason):
                        self.build(app, package, output)
                    self.assertFalse(output.exists())
            path.write_bytes(b'{"identity": {}, "identity": {}}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.build(app, package, output)

    def test_sidecar_conflict_does_not_leave_mispaired_zip(self):
        app = APPS / "home-health"
        package = json.loads((app / "piphi-app.json").read_bytes())["packages"][0]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            sidecar = output / "home-health-0.1.2.manifest.json"
            sidecar.write_bytes(b"prior")
            with self.assertRaises(FileExistsError):
                self.build(app, package, output)
            self.assertEqual(sidecar.read_bytes(), b"prior")
            self.assertEqual(list(output.iterdir()), [sidecar])

    def test_reproducible_unsigned_builds(self):
        assets = {
            "io.piphi.home-health": set(),
            "io.piphi.whole-home-energy": set(),
            "io.piphi.awair-air-quality": {"assets/awair-widget.mjs"},
            "io.piphi.kasa-smart-home": {"assets/kasa-widget.mjs", "assets/kasa-metrics-widget.mjs",
                                          "themes/kasa.css", "themes/quiet.css"},
            "io.piphi.webrtc.camera": {"assets/webrtc-camera.mjs"},
            "io.piphi.widget.calendar-agenda": {"assets/calendar-agenda.mjs"},
            "io.piphi.widget.vacuum-map": {"assets/vacuum-map.mjs"},
            "io.piphi.zigbee2mqtt-network-map": {"assets/zigbee2mqtt-network-map.mjs", "themes/network-map.css"},
        }
        sources = {
            package["id"]: pointer.parent
            for pointer in APPS.glob("*/piphi-app.json")
            for package in json.loads(pointer.read_bytes())["packages"]
        }
        self.assertEqual(sources.keys(), assets.keys())
        with tempfile.TemporaryDirectory() as tmp:
            outputs = []
            for run in ("first", "second"):
                directory = Path(tmp) / run
                process = subprocess.run(
                    [sys.executable, ROOT / "scripts/offline_widgets.py", directory],
                    capture_output=True, text=True,
                )
                self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
                rows = {row["id"]: row for row in json.loads(process.stdout)}
                self.assertEqual(rows.keys(), sources.keys())
                for package_id, app in sources.items():
                    row = rows[package_id]
                    expected = assets[package_id]
                    self.assertNotIn("blocked", row)
                    archive = directory / row["archive"]
                    data = archive.read_bytes()
                    manifest = json.loads(archive.with_suffix(".manifest.json").read_bytes())
                    artifact = manifest.pop("artifact")
                    source = json.loads((app / "package.source.json").read_bytes())
                    source.pop("runtime_contract", None)
                    source.pop("marketplace", None)
                    from widgets.package_contract import InstalledWidgetPackageManifest
                    normalized = InstalledWidgetPackageManifest.model_validate({**source, "artifact": artifact})
                    self.assertEqual(manifest, normalized.model_dump(mode="json", by_alias=True, exclude={"artifact"}))
                    self.assertIsNone(artifact["signature"])
                    self.assertIsNone(artifact["key_id"])
                    self.assertEqual(artifact["digest"], "sha256:" + hashlib.sha256(data).hexdigest())
                    self.assertEqual(artifact["size_bytes"], len(data))
                    with ZipFile(archive) as bundle:
                        self.assertCountEqual(bundle.namelist(), expected | {"package.source.json"})
                        self.assertEqual(json.loads(bundle.read("package.source.json")), manifest)
                        self.assertNotIn("runtime_contract", manifest)
                        for name in expected:
                            original = (app / name).read_bytes()
                            self.assertEqual(bundle.read(name), original.replace(b"\r\n", b"\n"))
                outputs.append({p.name: p.read_bytes() for p in directory.iterdir()})
            self.assertEqual(len(outputs[0]), 2 * len(sources))
            self.assertEqual(*outputs)

    def test_package_versions_and_card_targets_agree_with_core(self):
        with patch.object(sys, "path", [str(CORE / "src/piphi_network_core"), *sys.path]):
            from widgets.package_contract import WidgetDefinition

            for source in APPS.glob("*/package.source.json"):
                with self.subTest(app=source.parent.name):
                    document = json.loads(source.read_bytes())
                    package = json.loads((source.parent / "piphi-app.json").read_bytes())["packages"][0]
                    self.assertEqual(document["identity"]["version"], package["version"])
                    for widget in document["widgets"]:
                        WidgetDefinition.model_validate(widget)
