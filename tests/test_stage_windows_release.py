import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stage_windows_release.py"
REVISION = "a" * 40


class StageWindowsReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = self.root / "app"
        self.app.mkdir()
        self.output = self.root / "candidate"
        self.binary = self.app / "worker.exe"
        dos = bytearray(64)
        dos[:2] = b"MZ"
        struct.pack_into("<I", dos, 60, len(dos))
        self.binary.write_bytes(dos + b"PE\0\0" + struct.pack("<H", 0x8664))
        package = {"id": "awair-element-local-api", "version": "0.1.17", "manifest": "manifest.json"}
        (self.app / "piphi-app.json").write_text(json.dumps({"packages": [package]}))
        self.manifest = self.app / "manifest.json"
        self.manifest.write_text(json.dumps(package))
        self.config = self.app / "bundle.json"
        self.config.write_text(json.dumps({
            "contract": "piphi.native-bundle-authoring.v1",
            "package_id": package["id"],
            "package_version": package["version"],
            "binary": "worker.exe",
            "target": {"platform": "windows", "architecture": "amd64"},
            "signing": {"kind": "authenticode"},
        }))

    def stage(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--app", str(self.app), "--config", str(self.config),
             "--source-revision", REVISION, "--output", str(self.output)],
            capture_output=True, text=True,
        )

    def test_stages_exact_executable_with_unsigned_source_receipt(self):
        result = self.stage()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads((self.output / "signing-input.json").read_text())
        self.assertEqual(receipt["source_revision"], REVISION)
        self.assertEqual(receipt["package_id"], "awair-element-local-api")
        self.assertEqual(receipt["package_version"], "0.1.17")
        self.assertEqual(receipt["status"], "pending_authenticode_signing")
        self.assertEqual(receipt["binary"]["sha256"], hashlib.sha256(self.binary.read_bytes()).hexdigest())
        self.assertEqual((self.output / receipt["binary"]["path"]).read_bytes(), self.binary.read_bytes())
        self.assertFalse(list(self.output.glob("*.native-artifact-set.json")))

    def test_rejects_version_mismatch_without_staging(self):
        self.manifest.write_text(json.dumps({"id": "awair-element-local-api", "version": "0.1.16"}))
        result = self.stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manifest ID or version", result.stderr)
        self.assertFalse(self.output.exists())

    def test_rejects_wrong_architecture_without_staging(self):
        data = bytearray(self.binary.read_bytes())
        struct.pack_into("<H", data, 68, 0xAA64)
        self.binary.write_bytes(data)
        result = self.stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a Windows amd64 PE", result.stderr)
        self.assertFalse(self.output.exists())
