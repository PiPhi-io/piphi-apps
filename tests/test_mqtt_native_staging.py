from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import stage_mqtt_native as staging  # noqa: E402
import package_mqtt_native as bundle  # noqa: E402


def pe_image(imports=(), delayed=()):
    data = bytearray(2048)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", data, 0x84, 0x8664, 1)
    struct.pack_into("<H", data, 0x94, 240)
    struct.pack_into("<H", data, 0x98, 0x20B)
    struct.pack_into("<I", data, 0x98 + 60, 0x200)
    struct.pack_into("<I", data, 0x98 + 108, 16)
    struct.pack_into("<IIII", data, 0x188 + 8, 0x600, 0x1000, 0x600, 0x200)
    cursor = 0x500
    for names, index, offset, width in ((imports, 1, 0x200, 20), (delayed, 13, 0x300, 32)):
        if not names:
            continue
        struct.pack_into("<II", data, 0x98 + 112 + index * 8, offset - 0x200 + 0x1000,
                         (len(names) + 1) * width)
        for count, name in enumerate(names):
            encoded = name.encode("ascii") + b"\0"
            data[cursor:cursor + len(encoded)] = encoded
            descriptor = offset + count * width
            if index == 13:
                struct.pack_into("<II", data, descriptor, 1, cursor - 0x200 + 0x1000)
            else:
                struct.pack_into("<I", data, descriptor + 12, cursor - 0x200 + 0x1000)
            cursor += len(encoded)
    return bytes(data)


class NativeAuditTests(unittest.TestCase):
    def test_reads_normal_and_delay_imports_without_executing_payload(self):
        image = pe_image(["KERNEL32.dll", "support.dll", "mosquitto.exe"], ["delayed.dll"])
        self.assertEqual(staging.pe_imports(image), ["delayed.dll", "kernel32.dll", "mosquitto.exe", "support.dll"])

    def test_malformed_import_directory_is_rejected(self):
        image = bytearray(pe_image(["support.dll"]))
        struct.pack_into("<I", image, 0x98 + 112 + 8, 0xFFFF0000)
        with self.assertRaisesRegex(ValueError, "PE"):
            staging.pe_imports(bytes(image))

    def test_missing_transitive_dll_is_not_treated_as_a_system_dependency(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "node.exe").write_bytes(pe_image(["kernel32.dll", "support.dll"]))
            (root / "support.dll").write_bytes(pe_image(delayed=["missing.dll"]))
            report = staging.audit_native(root, {"kernel32.dll"})
            self.assertEqual(report["missing"], [{"importer": "support.dll", "name": "missing.dll"}])
            (root / "missing.dll").write_bytes(pe_image(["api-ms-win-core-synch-l1-2-0.dll"]))
            report = staging.audit_native(root, {"kernel32.dll"})
            self.assertEqual(report["missing"], [])
            self.assertEqual(report["api_sets"], ["api-ms-win-core-synch-l1-2-0.dll"])

    def test_vc_redistributable_cannot_be_declared_a_windows_system_dll(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "mosquitto.exe").write_bytes(pe_image(["vcruntime140.dll"]))
            with self.assertRaisesRegex(ValueError, "system DLL policy"):
                staging.audit_native(root, {"vcruntime140.dll"})


class NpmFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.lock = {"lockfileVersion": 3, "packages": {
            "": {"name": "piphi-mqtt-broker", "version": "0.4.2"},
            "node_modules/mqtt": self.package("mqtt"),
            "node_modules/mqtt/node_modules/shared": self.package("shared"),
            "node_modules/shared": self.package("shared"),
            "node_modules/dev-tool": {**self.package("dev-tool"), "dev": True},
        }}
        for relative, metadata in self.lock["packages"].items():
            if not relative:
                continue
            name = relative.rsplit("node_modules/", 1)[1]
            path = self.root / relative
            path.mkdir(parents=True, exist_ok=True)
            (path / "package.json").write_text(json.dumps({"name": name, "version": metadata["version"]}))
            (path / "index.js").write_text("module.exports = 1;\n")
            (path / "LICENSE").write_text("Synthetic fixture license, not a real grant.\n")

    @staticmethod
    def package(name):
        return {"version": "1.0.0", "resolved": f"https://registry.npmjs.org/{name}/-/{name}-1.0.0.tgz",
                "integrity": "sha512-fixture", "license": "MIT"}


class NpmStagingTests(NpmFixture):
    def test_production_inventory_preserves_nested_paths_without_duplicates_or_dev_files(self):
        expected = ["node_modules/mqtt", "node_modules/mqtt/node_modules/shared", "node_modules/shared"]
        self.assertEqual(staging.production_packages(self.lock), expected)
        report = staging.inventory_npm(self.root, self.lock)
        self.assertEqual([item["path"] for item in report["packages"]], expected)
        files = report["files"]
        self.assertEqual(len(files), 9)
        self.assertEqual(len({item["path"] for item in files}), 9)
        self.assertFalse(any("dev-tool" in item["path"] for item in files))
        for item in files:
            self.assertEqual(item["sha256"], hashlib.sha256((self.root / item["path"]).read_bytes()).hexdigest())
        self.assertEqual(report, staging.inventory_npm(self.root, self.lock))
        self.assertEqual(report["packages"][0]["notices"], ["node_modules/mqtt/LICENSE"])

    def test_missing_or_substituted_production_package_blocks_inventory(self):
        path = self.root / "node_modules/mqtt/package.json"
        path.unlink()
        with self.assertRaises(ValueError):
            staging.inventory_npm(self.root, self.lock)
        path.write_text('{"name":"mqtt","version":"9.9.9"}')
        with self.assertRaisesRegex(ValueError, "identity"):
            staging.inventory_npm(self.root, self.lock)

    def test_linked_and_case_aliased_files_are_rejected(self):
        (self.root / "node_modules/mqtt/alias.js").hardlink_to(self.root / "node_modules/mqtt/index.js")
        with self.assertRaisesRegex(ValueError, "unaliased"):
            staging.inventory_npm(self.root, self.lock)

    def test_case_aliased_package_entries_are_rejected_before_copy(self):
        self.lock["packages"]["node_modules/MQTT"] = self.package("mqtt")
        with self.assertRaisesRegex(ValueError, "case-aliased"):
            staging.production_packages(self.lock)

    def test_unsupported_lock_or_unsafe_package_path_is_rejected(self):
        with self.assertRaises(ValueError):
            staging.production_packages({"lockfileVersion": 2, "packages": {}})
        self.lock["packages"]["node_modules/../outside"] = self.package("outside")
        with self.assertRaises(ValueError):
            staging.production_packages(self.lock)

    def test_nested_development_tree_is_not_implicitly_copied_with_parent(self):
        path = self.root / "node_modules/mqtt/node_modules/dev-only"
        path.mkdir()
        (path / "secret.txt").write_text("not a production dependency")
        report = staging.inventory_npm(self.root, self.lock)
        self.assertFalse(any("dev-only" in item["path"] for item in report["files"]))

    def test_private_package_file_is_rejected_instead_of_bundled(self):
        (self.root / "node_modules/mqtt/.env").write_text("SYNTHETIC_ONLY=true")
        with self.assertRaisesRegex(ValueError, "secrets"):
            staging.inventory_npm(self.root, self.lock)

    def test_runtime_dependencies_resolve_to_nearest_locked_production_package(self):
        path = "node_modules/mqtt"
        self.lock["packages"][path]["dependencies"] = {"shared": "^1.0.0"}
        metadata_path = self.root / path / "package.json"
        metadata = json.loads(metadata_path.read_text())
        metadata["dependencies"] = {"shared": "^1.0.0"}
        metadata_path.write_text(json.dumps(metadata))
        report = staging.inventory_npm(self.root, self.lock)
        self.assertIn({"package": path, "dependency": "shared", "resolved": "node_modules/mqtt/node_modules/shared",
                       "optional": False}, report["dependency_edges"])
        del self.lock["packages"]["node_modules/mqtt/node_modules/shared"]
        with self.assertRaisesRegex(ValueError, "production dependency"):
            staging.inventory_npm(self.root, self.lock)


class CompleteStagingTests(NpmFixture):
    def spec(self):
        app = self.root
        (app / "package.json").write_text('{"name":"piphi-mqtt-broker","version":"0.4.2","type":"module"}')
        (app / "package-lock.json").write_text(json.dumps(self.lock))
        (app / "scripts").mkdir()
        (app / "scripts/start-native.cmd").write_text("@echo off\nrem fixture only\n")
        compiled = app / "dist/src"
        compiled.mkdir(parents=True)
        for name in bundle.APP_MODULES:
            (compiled / f"{name}.js").write_text("// inert test fixture\n")
        license_file = app / "fixture-license.txt"
        license_file.write_text("Explicit synthetic fixture terms; no real grant.\n")
        native = app / "native"
        native.mkdir()
        native_files = []
        for name in ("node.exe", "mosquitto.exe", "mosquitto_passwd.exe"):
            data = pe_image(["kernel32.dll"])
            path = native / name
            path.write_bytes(data)
            native_files.append({"input": str(path), "name": name, "sha256": hashlib.sha256(data).hexdigest(),
                                 "source_url": "https://example.org/fixture", "license": "fixture"})
        return {
            "schema_version": 1, "platform": "windows", "arch": "x64",
            "source_revision": "a" * 40, "versions": {"node": "24.23.0", "mosquitto": "2.0.22", "openssl": "3.5.0"},
            "app_root": str(app), "native_files": native_files,
            "licenses": {"fixture": {"files": [{"input": str(license_file), "source_url": "https://example.org/terms"}]}},
            "app_license": "fixture", "system_dlls": ["kernel32.dll"], "npm_notices": {},
        }

    def test_complete_staging_is_deterministic_and_assembler_compatible(self):
        spec = self.spec()
        (self.root / ".env").write_text("SYNTHETIC_ONLY=true")
        (self.root / "private-state").mkdir()
        (self.root / "private-state/password").write_text("synthetic")
        first, second = self.root / "stage-one", self.root / "stage-two"
        report = staging.prepare_staging(spec, first)
        self.assertEqual(report["blockers"], [])
        self.assertEqual(report, staging.prepare_staging(spec, second))
        archive, manifest = bundle.assemble(first)
        self.assertEqual(archive, bundle.assemble(second)[0])
        self.assertFalse(manifest["signed"])
        files = {entry["path"] for entry in manifest["files"]}
        self.assertIn("app/start-native.cmd", files)
        self.assertIn("app/dependency-inventory.json", files)
        self.assertFalse(any("dev-tool" in name for name in files))
        self.assertFalse(any(".env" in name or "private-state" in name for name in files))

    def test_upstream_notice_remains_required_but_piphi_terms_are_informational(self):
        spec = self.spec()
        spec["app_license"] = None
        (self.root / "node_modules/mqtt/LICENSE").unlink()
        report = staging.audit_inputs(spec)
        self.assertTrue(any("PiPhi" in item for item in report["warnings"]))
        self.assertTrue(any("node_modules/mqtt" in item for item in report["blockers"]))
        output = self.root / "must-not-exist"
        with self.assertRaisesRegex(ValueError, "blockers"):
            staging.prepare_staging(spec, output)
        self.assertFalse(output.exists())

    def test_audit_cli_reports_blockers_with_exit_one_and_no_staging_writes(self):
        spec = self.spec()
        spec["app_license"] = None
        (self.root / "node_modules/mqtt/LICENSE").unlink()
        path = self.root / "inputs.json"
        path.write_text(json.dumps(spec))
        before = {item.relative_to(self.root).as_posix() for item in self.root.rglob("*")}
        result = subprocess.run([
            sys.executable, str(ROOT / "scripts/stage_mqtt_native.py"), "--spec", str(path), "--audit",
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(any("PiPhi" in warning for warning in report["warnings"]))
        self.assertTrue(any("node_modules/mqtt" in blocker for blocker in report["blockers"]))
        self.assertEqual(before, {item.relative_to(self.root).as_posix() for item in self.root.rglob("*")})

    def test_missing_dll_and_wrong_native_hash_block_staging(self):
        spec = self.spec()
        spec["system_dlls"] = []
        report = staging.audit_inputs(spec)
        self.assertTrue(any("kernel32.dll" in item for item in report["blockers"]))
        spec["native_files"][0]["sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "hash"):
            staging.audit_inputs(spec)

    def test_existing_output_is_preserved(self):
        spec = self.spec()
        output = self.root / "existing"
        output.mkdir()
        marker = output / "user-file"
        marker.write_text("untouched")
        with self.assertRaises((ValueError, FileExistsError)):
            staging.prepare_staging(spec, output)
        self.assertEqual(marker.read_text(), "untouched")

    def test_original_rtf_notice_with_terminal_nul_is_preserved_byte_for_byte(self):
        spec = self.spec()
        original = b"{\\rtf1\\ansi Synthetic fixture notice}\r\n\0"
        (self.root / "fixture-license.txt").write_bytes(original)
        output = self.root / "rtf-staging"
        staging.prepare_staging(spec, output)
        self.assertEqual((output / "licenses/fixture/00-fixture-license.txt").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
