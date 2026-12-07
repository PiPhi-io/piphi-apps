from __future__ import annotations

import copy
import json
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import review_deployments
from deployment_options import validate_deployment_options, validate_deployment_review


class DeploymentReviewTests(unittest.TestCase):
    def setUp(self):
        self.policy = review_deployments.load_policy()
        self.baseline = json.loads((ROOT / "docs/deployment-baseline.json").read_text(encoding="utf-8"))
        self.reviewed_records = review_deployments.reviewed_package_records(self.policy, self.baseline)

    def test_all_integration_service_identities_are_reviewed(self):
        records = self.baseline["packages"]
        self.assertEqual(len(records), 58)
        self.assertEqual(set(records), set(self.policy["decisions"]))
        self.assertEqual(len({row["id"] for row in records.values()}), 58)
        self.assertEqual(Counter(row["kind"] for row in records.values()), {"integration": 47, "platform_service": 11})
        self.assertNotEqual(records["piphi-network-airthings"]["id"], "piphi-network-airthings")

    def test_each_manifest_contains_the_reviewed_fields(self):
        activations = Counter()
        option_count = 0
        for folder, record in self.reviewed_records.items():
            manifest = json.loads((ROOT / record["manifest"]).read_text(encoding="utf-8"))
            expected = review_deployments.proposed_fields(folder, record, self.policy)
            for key in ("deployment_review", "deployment_options"):
                self.assertEqual(manifest.get(key), expected.get(key), folder)
            validate_deployment_review(manifest["deployment_review"])
            activations[manifest["deployment_review"]["activation"]] += 1
            if "deployment_options" in manifest:
                validate_deployment_options(manifest["deployment_options"])
                option_count += 1
        self.assertEqual(option_count, 45)
        self.assertEqual(activations, {
            "candidate-options": 23, "reviewed-options": 20, "hardware-selection-required": 4,
            "legacy-declarations-preserved": 7, "implementation-blocked": 4,
        })

    def test_platform_source_reviews_pin_exact_inputs_without_execution_changes(self):
        revision = "cc8aa136bbc7be1032e634c300956c1fb44b8618"
        folders = {
            "piphi-network-" + name for name in (
                "android-tv", "bermuda-presence", "knx", "modbus",
                "reolink", "sonoff-lan", "zigbee", "zwave",
            )
        }
        updates = self.policy["reviewed_package_updates"]
        self.assertEqual(len(updates), 20)
        revisions = {folder: revision for folder in folders}
        revisions["piphi-network-reolink"] = "eac024ad723ab9548db3a9afc60554511f03ad3d"
        self.assertEqual(
            {folder: updates[folder]["source_revision"] for folder in folders}, revisions,
        )
        report = json.loads((ROOT / "docs/deployment-review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["reviewed_package_updates"], updates)
        for folder in folders:
            with self.subTest(folder=folder):
                baseline = self.baseline["packages"][folder]
                self.assertEqual(updates[folder]["baseline_manifest_sha256"], baseline["preserved_manifest_sha256"])
                pinned_revision = revisions[folder]
                pinned = json.loads(review_deployments.git("show", f"{pinned_revision}:{baseline['manifest']}"))
                manifest = json.loads((ROOT / baseline["manifest"]).read_text(encoding="utf-8"))
                self.assertEqual(manifest["deployment_review"]["source_revision"], pinned_revision)
                self.assertEqual(manifest["deployment_review"]["activation"], "reviewed-options")
                self.assertEqual(manifest["deployment_review"]["evidence"], "source-review-only")
                self.assertEqual(
                    {k: v for k, v in manifest.items() if k != "deployment_review"},
                    {k: v for k, v in pinned.items() if k != "deployment_review"},
                )
                expected = review_deployments.proposed_fields(folder, self.reviewed_records[folder], self.policy)
                self.assertEqual(manifest["deployment_review"], expected["deployment_review"])
                review_deployments.verify_preserved(
                    manifest, self.reviewed_records[folder],
                    expected_options=manifest.get("deployment_options"),
                )

    def test_legacy_windows_and_macos_choices_are_not_shadowed(self):
        for folder, record in self.baseline["packages"].items():
            if any(platform in record["runtime_types"] for platform in ("windows", "macos")):
                proposed = review_deployments.proposed_fields(folder, record, self.policy)
                self.assertNotIn("deployment_options", proposed)
                self.assertEqual(proposed["deployment_review"]["activation"], "legacy-declarations-preserved")

    def test_candidate_and_hardware_actions_never_claim_windows_support(self):
        for folder, record in self.baseline["packages"].items():
            fields = review_deployments.proposed_fields(folder, record, self.policy)
            options = fields.get("deployment_options", {})
            if fields["deployment_review"]["activation"] == "hardware-selection-required":
                self.assertNotIn("windows", options.get("platforms", {}))
            windows = options.get("platforms", {}).get("windows", {})
            for choice in windows.get("backends", {}).values():
                self.assertEqual(choice["status"], "candidate")
            if fields["deployment_review"]["recommendation"] == "implementation-blocked":
                self.assertEqual(fields["deployment_review"]["windows_backends"], [])
                self.assertNotIn("deployment_options", fields)

    def test_parent_and_companion_preferences_are_independent(self):
        self.assertEqual(self.policy["decisions"]["piphi-network-zigbee"][0], "either")
        self.assertEqual(self.policy["decisions"]["piphi-network-zigbee2mqtt"][0], "docker-preferred")
        self.assertEqual(self.policy["decisions"]["piphi-network-nut"][2], ["selected-upsd-endpoint", "upsd-tls-policy"])
        self.assertIn("conditional-adb-provisioning", self.policy["decisions"]["piphi-network-android-tv"][2])
        self.assertIn("gateway-dependency-contract", self.policy["decisions"]["piphi-network-bermuda-presence"][2])

    def test_preservation_guard_rejects_non_deployment_changes(self):
        for field in ("version", "platforms", "requires", "runtime", "image"):
            manifest = {"id": "test", field: "original"}
            record = {
                "manifest": "synthetic", "existing_options": None,
                "preserved_manifest_sha256": review_deployments.semantic_sha(manifest),
            }
            candidate = {**manifest, "deployment_review": {}, "deployment_options": {}}
            review_deployments.verify_preserved(candidate, record)
            candidate[field] = "changed"
            with self.subTest(field=field), self.assertRaises(ValueError):
                review_deployments.verify_preserved(candidate, record)

    def test_existing_execution_options_are_protected(self):
        manifest = {"id": "test", "deployment_options": {"original": True}}
        record = {
            "manifest": "synthetic", "existing_options": manifest["deployment_options"],
            "preserved_manifest_sha256": review_deployments.semantic_sha(manifest),
        }
        changed = copy.deepcopy(manifest)
        changed["deployment_options"] = {"different": True}
        with self.assertRaises(ValueError):
            review_deployments.verify_preserved(changed, record)

    def test_review_schema_cannot_turn_source_evidence_into_certification(self):
        record = self.baseline["packages"]["piphi-network-met-no"]
        original = review_deployments.proposed_fields("piphi-network-met-no", record, self.policy)["deployment_review"]
        for field, value in (
            ("evidence", "physical-device-certified"), ("schema_version", True),
            ("source_revision", "main"), ("windows_backends", ["docker", "docker"]),
            ("activation", "implementation-blocked"), ("notes", ""),
        ):
            invalid = {**original, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_deployment_review(invalid)
        with self.assertRaises(ValueError):
            validate_deployment_review({**original, "verified": True})

    def test_generated_report_tracks_reviewed_metadata(self):
        report = json.loads((ROOT / "docs/deployment-review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["packages_reviewed"], 58)
        self.assertEqual(report["recommendations"], {
            "docker-preferred": 6, "native-preferred": 4, "either": 39,
            "hardware-dependent": 5, "implementation-blocked": 4,
        })
        for row in report["packages"]:
            expected = review_deployments.proposed_fields(row["folder"], self.reviewed_records[row["folder"]], self.policy)
            for key, value in expected["deployment_review"].items():
                self.assertEqual(row[key], value)

    def test_source_updates_are_exact_reviewed_dockerfile_transitions(self):
        accepted = review_deployments.reviewed_source_digests(self.policy, self.baseline)
        path = "apps/services/piphi-mqtt-broker/Dockerfile"
        self.assertEqual(set(accepted), {path})
        self.assertEqual(
            accepted[path], self.policy["reviewed_source_updates"][path]["reviewed_sha256"],
        )
        self.assertEqual(
            self.reviewed_records["piphi-mqtt-broker"]["source_inputs"][path],
            review_deployments.sha((ROOT / path).read_text(encoding="utf-8").encode()),
        )
        for change in (
            {"baseline_sha256": "0" * 64}, {"reviewed_sha256": "main"},
            {"reason": ""}, {"evidence": ""}, {"unexpected": True},
        ):
            policy = copy.deepcopy(self.policy)
            policy["reviewed_source_updates"][path].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                review_deployments.reviewed_source_digests(policy, self.baseline)

    def test_source_updates_cannot_amend_manifest_or_package_metadata(self):
        original = next(iter(self.policy["reviewed_source_updates"].values()))
        for path in ("apps/services/piphi-mqtt-broker/src/manifest.json",
                     "apps/services/piphi-mqtt-broker/piphi-app.json", "../Dockerfile"):
            policy = {**self.policy, "reviewed_source_updates": {path: original}}
            with self.subTest(path=path), self.assertRaises(ValueError):
                review_deployments.reviewed_source_digests(policy, self.baseline)


if __name__ == "__main__":
    unittest.main()
