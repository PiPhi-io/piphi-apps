from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import package_mqtt_native as bundle  # noqa: E402


def binary(platform, arch):
    # Deliberately NOT executable fixtures: header checks must never be
    # described as binary validity, admission or runtime qualification.
    data = bytearray(128)
    if platform == "windows":
        data[:2] = b"MZ"
        struct.pack_into("<I", data, 0x3C, 64)
        data[64:68] = b"PE\0\0"
        struct.pack_into("<H", data, 68, 0x8664 if arch == "x64" else 0xAA64)
    else:
        data[:4] = b"\xcf\xfa\xed\xfe"
        struct.pack_into("<I", data, 4, 0x01000007 if arch == "x64" else 0x0100000C)
    return bytes(data)


class MqttNativeBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.lock = self.seed("windows", "x64")

    def seed(self, platform, arch):
        suffix = ".exe" if platform == "windows" else ""
        files = {
            **{f"bin/{name}{suffix}": binary(platform, arch) for name in ("node", "mosquitto", "mosquitto_passwd")},
            **{f"app/dist/src/{name}.js": b"// inert compiled-module fixture\n" for name in bundle.APP_MODULES},
            "app/package.json": b'{"name":"piphi-mqtt-broker","version":"0.4.2","type":"module"}',
            "app/node_modules/mqtt/package.json": b'{"name":"mqtt","version":"5.14.1"}',
            "licenses/NOTICE.txt": b"Fixture license; not an upstream redistribution grant.\n",
        }
        lock = {
            "schema_version": 1, "platform": platform, "arch": arch,
            "source_revision": "67534db9c9a538d62405313b4a2dfd124a9f24e0",
            "versions": {"mosquitto": "2.0.22", "node": "24.0.0", "openssl": "3.5.10"},
            "files": [],
        }
        for name, data in files.items():
            path = self.staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            lock["files"].append({
                "path": name, "sha256": hashlib.sha256(data).hexdigest(),
                "source_url": "https://example.org/fixture/source",
                "license": "licenses/NOTICE.txt",
            })
        self.save(lock)
        return lock

    def save(self, lock):
        (self.staging / "bundle-input.json").write_text(json.dumps(lock), encoding="utf-8")

    def test_all_four_targets_remain_inert_and_archive_is_deterministic(self):
        for platform, arch in sorted(bundle.TARGETS):
            with self.subTest(platform=platform, arch=arch):
                self.lock = self.seed(platform, arch)
                first, manifest = bundle.assemble(self.staging)
                second, _ = bundle.assemble(self.staging)
                self.assertEqual(first, second)
                self.assertFalse(manifest["runtime_qualified"])
                self.assertFalse(manifest["installable"])
                self.assertFalse(manifest["signed"])
                self.assertEqual(manifest["development_control_contract"], "piphi.mqtt-worker-control.v1")
                with zipfile.ZipFile(io.BytesIO(first)) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertNotIn("bundle-input.json", archive.namelist())
                    self.assertEqual(len(archive.namelist()), len(manifest["files"]) + 1)
                    for entry in manifest["files"]:
                        self.assertEqual(hashlib.sha256(archive.read(entry["path"])).hexdigest(), entry["sha256"])

    def test_tampered_payload_rejected(self):
        (self.staging / "bin/node.exe").write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            bundle.assemble(self.staging)

    def test_managed_bundle_requires_owned_launcher_and_emits_mqtt_descriptor(self):
        with self.assertRaisesRegex(ValueError, "signable launcher"):
            bundle.assemble(self.staging, managed=True)
        data = binary("windows", "x64")
        (self.staging / "bin/piphi-mqtt.exe").write_bytes(data)
        self.lock["files"].append({
            "path": "bin/piphi-mqtt.exe", "sha256": hashlib.sha256(data).hexdigest(),
            "source_url": "https://example.org/fixture/launcher", "license": "licenses/NOTICE.txt",
        })
        self.save(self.lock)
        with self.assertRaisesRegex(ValueError, "payload binding"):
            bundle.assemble(self.staging, managed=True)
        binding, _ = bundle.assemble(self.staging, managed=True, prepare_binding=True)
        digest = hashlib.sha256(binding).hexdigest()
        data = bytearray(1024)
        data[:128] = binary("windows", "x64")
        struct.pack_into("<H", data, 70, 1)
        struct.pack_into("<H", data, 84, 240)
        struct.pack_into("<H", data, 88, 0x20B)
        data[328:336] = b".text\0\0\0"
        struct.pack_into("<II", data, 344, 512, 512)
        marker = ("PIPHI_MQTT_PAYLOAD_SHA256=" + digest).encode()
        data[512:512 + len(marker)] = marker
        (self.staging / "bin/piphi-mqtt.exe").write_bytes(data)
        self.lock["files"][-1]["sha256"] = hashlib.sha256(data).hexdigest()
        self.save(self.lock)
        archive_bytes, manifest = bundle.assemble(self.staging, managed=True)
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            descriptor = json.loads(archive.read("piphi-runtime.json"))
            self.assertEqual(archive.read("payload-integrity.json"), binding)
            inventory = json.loads(binding)["files"]
            self.assertIn("piphi-runtime.json", inventory)
            self.assertNotIn("bin/piphi-mqtt.exe", inventory)
            self.assertEqual(descriptor["source_revision"], self.lock["source_revision"])
        self.assertEqual(descriptor["runtime_contract"], "piphi.runtime-mqtt.v1")
        self.assertEqual(descriptor["entrypoint"], "bin/piphi-mqtt.exe")
        self.assertNotIn("endpoint", descriptor)
        self.assertEqual(manifest["version"], descriptor["package_version"])
        self.assertTrue(manifest["admission_required"])
    def test_wrong_os_and_architecture_rejected_even_with_valid_hash(self):
        for platform, arch in (("macos", "x64"), ("windows", "arm64")):
            with self.subTest(platform=platform, arch=arch):
                data = binary(platform, arch)
                (self.staging / "bin/node.exe").write_bytes(data)
                self.lock["files"][0]["sha256"] = hashlib.sha256(data).hexdigest()
                self.save(self.lock)
                with self.assertRaises(ValueError):
                    bundle.assemble(self.staging)

    def test_unknown_or_unpinned_versions_and_fields_rejected(self):
        for field, value in (
            ("schema_version", True), ("schema_version", 2), ("arch", "x86"),
            ("platform", "linux"), ("source_revision", "main"),
            ("versions", {"node": ">=20", "mosquitto": "2.0.22", "openssl": "3.5.10"}),
            ("versions", {"node": "24.0.0", "mosquitto": "2.1.4", "openssl": "3.5.10"}),
            ("versions", {"node": "20.20.0", "mosquitto": "2.0.22", "openssl": "3.5.10"}),
        ):
            lock = copy.deepcopy(self.lock)
            lock[field] = value
            self.save(lock)
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                bundle.assemble(self.staging)
        lock["run"] = "arbitrary command"
        self.save(lock)
        with self.assertRaises(ValueError):
            bundle.assemble(self.staging)

    def test_path_traversal_and_nonportable_names_rejected(self):
        for path in (
            "../outside", "/etc/passwd", "C:/secret", r"bin\evil.exe", "bin/../evil",
            "bin//evil", "bin/CON.exe", "bin/CON .exe", "app/NUL", "app/foo.", "app/evil:stream",
            "app/.env", "app/secrets/password", "app/state/password", "app/a\nb", "app/trailing ",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                bundle.safe_path(path)

    def test_portable_interior_spaces_preserve_real_npm_package_files(self):
        self.assertEqual(str(bundle.safe_path("app/node_modules/help-me/fixture/hello world.txt")),
                         "app/node_modules/help-me/fixture/hello world.txt")

    def test_case_alias_and_file_directory_conflicts_rejected(self):
        for path in ("bin/NODE.exe", "app/package.json/child"):
            lock = copy.deepcopy(self.lock)
            lock["files"].append({**lock["files"][0], "path": path})
            self.save(lock)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "conflicting"):
                bundle.assemble(self.staging)

    def test_missing_components_rejected(self):
        for missing in ("bin/node.exe", "bin/mosquitto_passwd.exe", "app/dist/src/healthcheck.js", "app/dist/src/native-state.js",
                        "app/dist/src/native-identity.js", "app/dist/src/native-generation.js",
                        "app/dist/src/native-worker.js", "app/dist/src/native-runtime.js", "app/dist/src/native-cli.js",
                        "app/dist/src/native-guard-client.js", "app/dist/src/native-guardian.js", "app/dist/src/native-process.js",
                        "app/dist/src/native-bundle.js",
                        "app/dist/src/native-control.js", "app/dist/src/native-chief-contract.js",
                        "app/node_modules/mqtt/package.json"):
            lock = copy.deepcopy(self.lock)
            lock["files"] = [entry for entry in lock["files"] if entry["path"] != missing]
            self.save(lock)
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "Missing broker"):
                bundle.assemble(self.staging)

    def test_missing_license_and_private_source_urls_rejected(self):
        for url in ("http://example.org/binary", "https://user:token@example.org/file",
                    "https://example.org/file?token=secret", "https://example.org/file#secret"):
            lock = copy.deepcopy(self.lock)
            lock["files"][0]["source_url"] = url
            self.save(lock)
            with self.subTest(url=url), self.assertRaises(ValueError):
                bundle.assemble(self.staging)
        lock = copy.deepcopy(self.lock)
        lock["files"][0]["license"] = "licenses/missing"
        self.save(lock)
        with self.assertRaisesRegex(ValueError, "Missing or empty bundled license"):
            bundle.assemble(self.staging)

    def test_file_size_bound_is_enforced_before_read(self):
        with patch.object(bundle, "MAX_FILE_BYTES", 64):
            with self.assertRaisesRegex(ValueError, "size bound"):
                bundle.assemble(self.staging)

    def test_hardlinked_payload_rejected(self):
        path = self.staging / "bin/node.exe"
        (self.root / "aliased-node").hardlink_to(path)
        with self.assertRaisesRegex(ValueError, "unaliased"):
            bundle.assemble(self.staging)

    def test_symlink_and_windows_reparse_points_fail_before_read(self):
        for mode, attributes in ((stat.S_IFLNK, 0), (stat.S_IFDIR, 0x400)):
            info = SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
            with self.subTest(attributes=attributes), patch.object(Path, "lstat", return_value=info):
                with self.assertRaisesRegex(ValueError, "symlinks or reparse"):
                    bundle.assemble(self.staging)

    def test_malformed_pe_and_universal_macho_are_not_accepted(self):
        data = bytearray(binary("windows", "x64"))
        struct.pack_into("<I", data, 0x3C, 0xFFFFFFFF)
        with self.assertRaisesRegex(ValueError, "Invalid PE"):
            bundle.check_binary(data, "windows", "x64")
        with self.assertRaisesRegex(ValueError, "thin 64-bit"):
            bundle.check_binary(b"\xca\xfe\xba\xbe" + bytes(60), "macos", "arm64")

    def test_cli_refuses_existing_archive(self):
        output = self.root / "candidate.zip"
        output.write_bytes(b"existing user file")
        result = subprocess.run([
            sys.executable, str(ROOT / "scripts/package_mqtt_native.py"),
            "--staging", str(self.staging), "--output", str(output),
        ], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output.read_bytes(), b"existing user file")

    def test_cli_writes_only_candidate_zip(self):
        output = self.root / "candidate.zip"
        result = subprocess.run([
            sys.executable, str(ROOT / "scripts/package_mqtt_native.py"),
            "--staging", str(self.staging), "--output", str(output),
        ], capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        self.assertFalse(report["runtime_qualified"])
        self.assertEqual(report["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertEqual({path.name for path in self.root.iterdir()}, {"staging", "candidate.zip"})


if __name__ == "__main__":
    unittest.main()
