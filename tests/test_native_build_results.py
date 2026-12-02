import importlib.util
import json
import struct
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "verify_native_build_results",
    Path(__file__).resolve().parents[1] / "scripts/verify_native_build_results.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class NativeBuildResultTests(unittest.TestCase):
    def test_pe_machine_is_checked_without_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "fixture.exe"
            header = bytearray(64)
            header[:2] = b"MZ"
            struct.pack_into("<I", header, 0x3C, 64)
            file.write_bytes(header + b"PE\x00\x00" + struct.pack("<H", 0x8664))
            MODULE.verify_pe(file)
            file.write_bytes(header + b"PE\x00\x00" + struct.pack("<H", 0xAA64))
            with self.assertRaisesRegex(ValueError, "amd64"):
                MODULE.verify_pe(file)
            file.write_bytes(b"not an executable")
            with self.assertRaises(ValueError):
                MODULE.verify_pe(file)

    def test_receipt_paths_cannot_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            for relative in ("../secret", str(Path(directory).resolve())):
                with self.assertRaises(ValueError):
                    MODULE.confined(Path(directory), relative)

    def test_missing_candidate_is_failure_not_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = {"packages": [{"id": "example", "path": "unused", "disposition": "executable-candidate"}]}
            report = {
                "contract": "piphi.native-binary-catalog-results.v1", "total": 1, "failed": 1,
                "qualifies_runtime_or_distribution": False,
                "packages": [{"id": "example", "disposition": "executable-candidate", "status": "prepared-environment-unavailable"}],
            }
            (root / "native-build-catalog.json").write_text(json.dumps(catalog))
            (root / "catalog-results.json").write_text(json.dumps(report))
            result = MODULE.verify_results(root, root)
            self.assertEqual(result["built"], 0)
            self.assertEqual(result["unsuccessful_candidates"], 1)
            self.assertFalse(result["applications_executed"])
            report["failed"] = 0
            (root / "catalog-results.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "count"):
                MODULE.verify_results(root, root)
            report["packages"] = []
            (root / "catalog-results.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "incomplete"):
                MODULE.verify_results(root, root)


if __name__ == "__main__":
    unittest.main()
