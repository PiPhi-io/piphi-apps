from __future__ import annotations

import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from deployment_options import validate_deployment_options


def declaration():
    return {
        "schema_version": 1,
        "platforms": {"windows": {
            "preferred_backend": "docker",
            "backends": {"docker": {
                "status": "candidate", "requirements": ["selected-sdr-access"],
            }},
        }},
    }


class DeploymentOptionsTests(unittest.TestCase):
    def test_valid_declarations_are_not_modified(self):
        value = declaration()
        original = copy.deepcopy(value)
        validate_deployment_options(value)
        self.assertEqual(value, original)

    def test_bad_fields_and_types_are_rejected(self):
        invalid = [
            None, {}, {"schema_version": True, "platforms": {}},
            {"schema_version": 2, "platforms": {}},
            {"schema_version": 1, "platforms": {"win32": {}}},
            {**declaration(), "run": "not a command contract"},
        ]
        for field, value in (
            ("preferred_backend", "auto"), ("preferred_backend", []),
            ("backends", []), ("backends", {"exe": {"status": "supported"}}),
            ("backends", {"native": {"status": "supported"}}),
            ("backends", {"docker": {"status": "qualified"}}),
            ("backends", {"docker": {"status": "candidate", "command": "ignored"}}),
        ):
            example = declaration()
            example["platforms"]["windows"][field] = value
            invalid.append(example)
        for requirements in (None, "", [""], ["a", "a"], [None], ["x" * 129], ["x"] * 33):
            example = declaration()
            example["platforms"]["windows"]["backends"]["docker"]["requirements"] = requirements
            invalid.append(example)
        for example in invalid:
            with self.subTest(example=example), self.assertRaises(ValueError):
                validate_deployment_options(example)

    def test_core_contract_copy_is_pinned(self):
        # Core 6b1c9500, contracts/integrations/deployment-options.v1.schema.json.
        text = (ROOT / "contracts/deployment-options.v1.schema.json").read_text(encoding="utf-8")
        self.assertEqual(
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "9c630395c01c24251407bc153245e07e605372dd8fc47813ec85413adeb30e88",
        )

    def test_rtl433_parent_and_service_do_not_claim_windows_support(self):
        paths = [
            "apps/services/piphi-rtl433-bridge/src/manifest.json",
            "apps/integrations/piphi-network-433mhz/src/manifest.json",
        ]
        for path in paths:
            manifest = json.loads((ROOT / path).read_text(encoding="utf-8"))
            options = manifest["deployment_options"]
            validate_deployment_options(options)
            self.assertEqual(manifest["platforms"], ["linux"])
            self.assertNotIn("windows", manifest["runtime"])
            self.assertEqual(options["platforms"]["linux"]["backends"]["docker"]["status"], "supported")
            windows = options["platforms"]["windows"]
            self.assertEqual(
                windows["preferred_backend"],
                "docker" if path == paths[0] else "native",
            )
            for backend in windows["backends"].values():
                self.assertEqual(backend["status"], "candidate")
                self.assertIn("authenticated-rtl433-ingress", backend["requirements"])
                self.assertIn("host-container-routing", backend["requirements"])
        service, parent = [
            json.loads((ROOT / path).read_text(encoding="utf-8")) for path in paths
        ]
        self.assertEqual(parent["requires"]["services"][0]["id"], service["id"])
        self.assertNotIn("native", service["deployment_options"]["platforms"]["windows"]["backends"])
        self.assertIn("native", parent["deployment_options"]["platforms"]["windows"]["backends"])


if __name__ == "__main__":
    unittest.main()
