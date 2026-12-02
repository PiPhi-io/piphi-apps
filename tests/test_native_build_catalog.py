"""Source-only coverage and preservation guards for executable recipes."""
import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NativeBuildCatalogTests(unittest.TestCase):
    def test_catalog_covers_every_integration_and_service_once(self):
        catalog = json.loads((ROOT / "native-build-catalog.json").read_text())
        self.assertEqual(catalog["contract"], "piphi.native-binary-catalog.v1")
        discovered = {}
        for category in ("integrations", "services"):
            for metadata_path in (ROOT / "apps" / category).glob("*/piphi-app.json"):
                metadata = json.loads(metadata_path.read_text())
                for package in metadata["packages"]:
                    if package["type"] == "widget":
                        continue
                    self.assertNotIn(package["id"], discovered)
                    discovered[package["id"]] = (metadata_path.parent, package)
        rows = catalog["packages"]
        self.assertEqual(len({row["id"] for row in rows}), len(rows))
        self.assertEqual({row["id"] for row in rows}, set(discovered))
        for row in rows:
            with self.subTest(package=row["id"]):
                folder, package = discovered[row["id"]]
                self.assertEqual((ROOT / row["path"]).resolve(), folder.resolve())
                self.assertTrue(row["reason"].strip())
                manifest = json.loads((folder / package["manifest"]).read_text())
                recommendation = manifest["deployment_review"]["recommendation"]
                if recommendation in ("implementation-blocked", "docker-preferred"):
                    self.assertEqual(row["disposition"], recommendation)
                if row["disposition"] != "executable-candidate":
                    self.assertNotIn("profile", row)
                    continue
                profile = json.loads((folder / row["profile"]).read_text())
                self.assertEqual(profile["package_id"], row["id"])
                self.assertEqual(profile["package_version"], package["version"])
                self.assertEqual(profile["package_version"], manifest["version"])
                self.assertEqual(profile["target"], {"platform": "windows", "architecture": "amd64"})
                self.assertEqual(profile["pyinstaller_version"], "6.20.0")
                module, member = profile["entrypoint"].split(":")
                self.assertRegex(module, r"^[a-zA-Z_]\w*(\.[a-zA-Z_]\w*)*$")
                source = folder / profile["source_directory"] / (module.replace(".", "/") + ".py")
                tree = ast.parse(source.read_text(encoding="utf-8-sig"))
                if profile["launch_contract"] == "chief-pull-only":
                    self.assertEqual(member, "main")
                    self.assertTrue(module.endswith(".native"))
                    self.assertTrue(any(isinstance(node, ast.FunctionDef) and node.name == member for node in tree.body))
                else:
                    self.assertEqual(profile["launch_contract"], "unqualified-development")
                    self.assertEqual(profile["entrypoint_kind"], "asgi")
                    self.assertEqual(member, "app")
                    self.assertTrue(any(
                        isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "app" for target in node.targets)
                        or isinstance(node, ast.ImportFrom)
                        and any(alias.name == "app" for alias in node.names)
                        for node in tree.body
                    ))
                for data in profile.get("data_files", []):
                    self.assertNotIn("..", Path(data["source"]).parts)
                    self.assertFalse(Path(data["source"]).is_absolute())
                    self.assertTrue((folder / data["source"]).is_file())
                    self.assertTrue(re.fullmatch(r"\.|[A-Za-z0-9_]+(/[A-Za-z0-9_]+)*", data["destination"]))

    def test_physical_hardware_is_not_a_software_build_gate(self):
        rows = {row["id"]: row for row in json.loads((ROOT / "native-build-catalog.json").read_text())["packages"]}
        for package_id in ("piphi-ble-gateway-sidecar", "piphi-modbus-rtu-sidecar"):
            self.assertEqual(rows[package_id]["disposition"], "executable-candidate")
        # Do not use stale Python metadata to misidentify the active GPS runtime.
        self.assertEqual(rows["official-usb-gps-integration"]["disposition"], "toolchain-deferred")
        profile = json.loads((ROOT / rows["piphi-network-ipp"]["path"] / "native-build.json").read_text())
        self.assertEqual(profile["python_version"], "3.14")
        self.assertIn("pyipp", profile["collect_all"])
        self.assertNotIn("aioipp", profile["collect_all"])


if __name__ == "__main__":
    unittest.main()
