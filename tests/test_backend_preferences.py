from __future__ import annotations

import copy
import json
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

# These repository scripts are intentionally imported after the explicit path.
import backend_preferences  # noqa: E402
import build_backend_research  # noqa: E402
import review_deployments  # noqa: E402
from deployment_options import validate_deployment_review, validate_platform_plans  # noqa: E402


class BackendPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.baseline = json.loads((ROOT / "docs/deployment-baseline.json").read_text(encoding="utf-8"))
        self.policy = review_deployments.load_policy()
        self.reviewed_records = review_deployments.reviewed_package_records(self.policy, self.baseline)
        self.preferences = backend_preferences.load_policy(self.baseline["packages"].keys())

    def test_all_58_packages_have_explicit_choices_for_every_os(self):
        self.assertEqual(len(self.preferences["decisions"]), 58)
        for folder, record in self.baseline["packages"].items():
            manifest = json.loads((ROOT / record["manifest"]).read_text(encoding="utf-8"))
            review = manifest["deployment_review"]
            validate_deployment_review(review)
            decision = self.preferences["decisions"][folder]
            self.assertEqual(review["platform_preferences"], {p: decision[p] for p in backend_preferences.PLATFORMS})
            self.assertEqual(review["preference_source_revision"], self.preferences["source_revision"])
            self.assertEqual(review["preference_reason"], decision["reason"])
        for platform, expected in (
            ("linux", {"docker": 50, "native": 8}),
            ("windows", {"native": 54, "docker": 4}),
            ("macos", {"native": 56, "docker": 2}),
        ):
            self.assertEqual(Counter(d[platform] for d in self.preferences["decisions"].values()), expected)

    def test_all_execution_changes_are_preferences_not_new_eligibility(self):
        changed = []
        for folder, record in self.reviewed_records.items():
            before = review_deployments.proposed_fields(folder, record, self.policy, preferences=False)
            after = review_deployments.proposed_fields(folder, record, self.policy, preferences=self.preferences)
            old, new = before.get("deployment_options"), after.get("deployment_options")
            backend_preferences.verify_preference_only_options(old, new)
            if old != new:
                changed.append(folder)
            manifest = json.loads((ROOT / record["manifest"]).read_text(encoding="utf-8"))
            review_deployments.verify_preserved(manifest, record, expected_options=new)
            if new:
                self.assertNotIn("macos", new["platforms"])
                for platform, options in new["platforms"].items():
                    if self.preferences["decisions"][folder][platform] in options["backends"]:
                        self.assertEqual(options["preferred_backend"], self.preferences["decisions"][folder][platform])
        self.assertEqual(len(changed), 26)

    def test_legacy_paths_stay_explicitly_unmigrated(self):
        legacy = []
        for folder, record in self.baseline["packages"].items():
            if any(p in record["runtime_types"] for p in ("windows", "macos")):
                legacy.append(folder)
                manifest = json.loads((ROOT / record["manifest"]).read_text(encoding="utf-8"))
                self.assertNotIn("deployment_options", manifest)
                reviewed = self.reviewed_records[folder]
                self.assertEqual(
                    manifest["deployment_review"]["activation"],
                    "reviewed-options" if reviewed.get("reviewed_source_revision") else "legacy-declarations-preserved",
                )
                review_deployments.verify_preserved(manifest, reviewed)
        self.assertEqual(len(legacy), 9)
        # Desired native Zigbee2MQTT packaging is NOT its old proxy path.
        self.assertEqual(self.preferences["decisions"]["piphi-network-zigbee2mqtt"]["windows"], "native")

    def test_parents_do_not_inherit_companion_backend(self):
        pairs = [
            ("piphi-camera-stream", "piphi-webrtc-sidecar"),
            ("piphi-network-433mhz", "piphi-rtl433-bridge"),
            ("piphi-network-matter", "piphi-matter-js-sidecar"),
            ("piphi-network-zigbee", "piphi-network-zigbee2mqtt"),
        ]
        for parent, service in pairs:
            for platform in ("windows", "macos"):
                self.assertEqual(self.preferences["decisions"][parent][platform], "native")
                self.assertEqual(self.preferences["decisions"][service][platform],
                                 "docker" if service == "piphi-matter-js-sidecar" and platform == "windows" else "native")

    def test_unfinished_implementations_have_plans_without_execution_options(self):
        for folder in ("piphi-network-dyson", "piphi-network-i2c", "piphi-network-spi", "piphi-network-llm-vision"):
            decision = self.preferences["decisions"][folder]
            self.assertTrue(all(decision[p] in ("native", "docker") for p in backend_preferences.PLATFORMS))
            self.assertTrue(all(p["implementation_status"] == "not-implemented" for p in decision["platform_plans"].values()))
            fields = review_deployments.proposed_fields(folder, self.baseline["packages"][folder], self.policy)
            self.assertNotIn("deployment_options", fields)
            self.assertEqual(fields["deployment_review"]["activation"], "implementation-blocked")
            self.assertEqual(fields["deployment_review"]["windows_backends"], [])
            validate_deployment_review(fields["deployment_review"])
        atmotube = self.preferences["decisions"]["piphi-network-atmotube"]
        self.assertEqual(atmotube["platform_plans"]["linux"]["implementation_status"], "source-present")
        for p in ("windows", "macos"):
            self.assertEqual(atmotube[p], "native")
            self.assertEqual(atmotube["platform_plans"][p]["implementation_status"], "not-implemented")
        for folder in ("official-piphi-network-gps-integration", "piphi-modbus-rtu-sidecar", "piphi-zwave-js-sidecar"):
            record = self.baseline["packages"][folder]
            fields = review_deployments.proposed_fields(folder, record, self.policy)
            self.assertEqual(set(fields["deployment_options"]["platforms"]), {"linux"})

    def test_explicit_policy_cannot_silently_omit_a_package_or_platform(self):
        for mutation in ("package", "platform", "unknown", "reason", "revision", "version", "blank_choice"):
            policy = copy.deepcopy(self.preferences)
            folder = next(iter(policy["decisions"]))
            if mutation == "package":
                del policy["decisions"][folder]
            elif mutation == "platform":
                del policy["decisions"][folder]["macos"]
            elif mutation == "unknown":
                policy["decisions"][folder]["windows"] = "proxy"
            elif mutation == "blank_choice":
                policy["decisions"][folder]["windows"] = None
            elif mutation == "reason":
                policy["decisions"][folder]["reason"] = ""
            elif mutation == "version":
                policy["schema_version"] = True
            else:
                policy["source_revision"] = "main"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                backend_preferences.validate_policy(policy, self.baseline["packages"].keys())

    def test_option_delta_guard_rejects_status_requirements_platforms_and_backends(self):
        before = {"schema_version": 1, "platforms": {"windows": {
            "preferred_backend": "docker", "backends": {
                "docker": {"status": "candidate", "requirements": ["routing"]},
                "native": {"status": "candidate", "requirements": ["signing"]},
            },
        }}}
        for mutation in ("status", "requirement", "platform", "backend", "missing", "schema"):
            after = copy.deepcopy(before)
            windows = after["platforms"]["windows"]
            if mutation == "status":
                windows["backends"]["native"]["status"] = "supported"
            elif mutation == "requirement":
                windows["backends"]["native"]["requirements"] = []
            elif mutation == "platform":
                after["platforms"]["macos"] = copy.deepcopy(windows)
            elif mutation == "backend":
                del windows["backends"]["native"]
            elif mutation == "missing":
                windows["preferred_backend"] = "proxy"
            else:
                after["schema_version"] = 2
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                backend_preferences.verify_preference_only_options(before, after)
        with self.assertRaises(ValueError):
            backend_preferences.verify_preference_only_options(None, before)

    def test_architectural_preference_cannot_invent_a_backend(self):
        fields = {"deployment_review": {}, "deployment_options": {
            "schema_version": 1, "platforms": {"windows": {
                "preferred_backend": "docker", "backends": {"docker": {"status": "candidate"}},
            }},
        }}
        before = copy.deepcopy(fields)
        result = backend_preferences.apply_preferences("piphi-network-awair-element", fields, self.preferences)
        self.assertEqual(fields, before)
        self.assertEqual(result["deployment_options"], before["deployment_options"])
        self.assertEqual(result["deployment_review"]["platform_preferences"]["windows"], "native")

    def test_undeclared_linux_and_sdr_targets_remain_advisory(self):
        for folder, platform in (
            ("piphi-network-atmotube", "linux"),
            ("piphi-rtl433-bridge", "windows"),
        ):
            record = self.baseline["packages"][folder]
            fields = review_deployments.proposed_fields(folder, record, self.policy)
            options = fields["deployment_options"]["platforms"][platform]
            self.assertEqual(fields["deployment_review"]["platform_preferences"][platform], "native")
            self.assertEqual(options["preferred_backend"], "docker")
            self.assertNotIn("native", options["backends"])

    def test_review_schema_requires_complete_preference_evidence(self):
        record = self.baseline["packages"]["piphi-network-met-no"]
        valid = review_deployments.proposed_fields("piphi-network-met-no", record, self.policy)["deployment_review"]
        for mutation in ("source", "reason", "platform", "backend", "partial"):
            value = copy.deepcopy(valid)
            if mutation == "source":
                value["preference_source_revision"] = "main"
            elif mutation == "reason":
                value["preference_reason"] = ""
            elif mutation == "platform":
                del value["platform_preferences"]["macos"]
            elif mutation == "backend":
                value["platform_preferences"]["windows"] = "proxy"
            else:
                del value["preference_reason"]
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate_deployment_review(value)
        blocked = copy.deepcopy(valid)
        blocked.update(recommendation="implementation-blocked", activation="implementation-blocked", windows_backends=[])
        with self.assertRaises(ValueError):
            validate_deployment_review(blocked)

    def test_generated_root_value_edit_preserves_other_bytes_and_is_idempotent(self):
        text = '{\n  "deployment_review": {\n    "notes": "old"\n  },\n  "runtime": {"linux": {"type":"container"}}\n}\n'
        value = {"notes": "new", "platform_preferences": {"linux": "docker", "windows": None, "macos": None}}
        updated = review_deployments.render_root_field(text, "deployment_review", value)
        self.assertIn('  "runtime": {"linux": {"type":"container"}}\n', updated)
        self.assertEqual(json.loads(updated)["deployment_review"], value)
        self.assertEqual(updated, review_deployments.render_root_field(updated, "deployment_review", value))
        with self.assertRaises(ValueError):
            review_deployments.render_root_field(text, "missing", value)

    def test_pinned_packaging_and_entrypoint_evidence_covers_every_package(self):
        evidence = review_deployments.preference_source_evidence({
            **self.baseline, "packages": self.reviewed_records,
        })
        self.assertEqual(evidence.keys(), self.baseline["packages"].keys())
        for folder, inputs in evidence.items():
            self.assertTrue(any(path.endswith("/piphi-app.json") for path in inputs), folder)
            self.assertTrue(any(path.lower().endswith("/dockerfile") for path in inputs), folder)
            self.assertTrue(all(len(digest) == 64 for digest in inputs.values()), folder)
        self.assertIn(
            "apps/services/piphi-ble-gateway-sidecar/src/piphi_ble_gateway_sidecar/scanner.py",
            evidence["piphi-ble-gateway-sidecar"],
        )
        report = json.loads((ROOT / "docs/deployment-review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["preference_source_evidence"], evidence)

    def test_plans_cannot_claim_support_or_omit_real_implementation_work(self):
        decision = self.preferences["decisions"]["piphi-network-llm-vision"]
        for mutation in ("supported", "no_work", "missing_os", "command", "empty_approach"):
            plans = copy.deepcopy(decision["platform_plans"])
            if mutation == "supported":
                plans["macos"]["implementation_status"] = "supported"
            elif mutation == "no_work":
                plans["macos"]["remaining_work"] = []
            elif mutation == "missing_os":
                del plans["macos"]
            elif mutation == "command":
                plans["macos"]["run"] = "arbitrary-command"
            else:
                plans["macos"]["approach"] = ""
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate_platform_plans(plans)
        fields = review_deployments.proposed_fields(
            "piphi-network-llm-vision", self.baseline["packages"]["piphi-network-llm-vision"], self.policy,
        )
        review = fields["deployment_review"]
        review["platform_plans"]["macos"]["implementation_status"] = "source-present"
        with self.assertRaises(ValueError):
            validate_deployment_review(review)

    def test_exact_predecessor_metadata_allows_only_known_review_transition(self):
        folder = "piphi-network-llm-vision"
        before = review_deployments.proposed_fields(folder, self.baseline["packages"][folder], self.policy, preferences=False)
        previous = backend_preferences.predecessor_fields(folder, before, self.preferences)
        self.assertEqual(previous["deployment_review"]["platform_preferences"], {
            "linux": None, "windows": None, "macos": None,
        })
        self.assertNotIn("platform_plans", previous["deployment_review"])
        self.assertIsNone(backend_preferences.predecessor_fields("piphi-network-met-no", before, self.preferences))

    def test_provisional_predecessor_accepts_git_crlf_checkout_not_content_drift(self):
        raw = (ROOT / "docs/backend-preferences-provisional.json").read_text(encoding="utf-8")
        folder = "piphi-network-met-no"
        fields = review_deployments.proposed_fields(folder, self.baseline["packages"][folder], self.policy, preferences=False)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs").mkdir()
            path = root / "docs/backend-preferences-provisional.json"
            path.write_bytes(raw.replace("\n", "\r\n").encode("utf-8"))
            with patch.object(backend_preferences, "ROOT", root):
                result = backend_preferences.provisional_fields(folder, fields)
                self.assertEqual(result["deployment_review"]["platform_preferences"]["windows"], "native")
                path.write_bytes((raw + " ").encode("utf-8"))
                with self.assertRaises(ValueError):
                    backend_preferences.provisional_fields(folder, fields)

    def test_all_recommendations_have_retrieved_citations_and_os_plans(self):
        research = json.loads((ROOT / "docs/backend-research.json").read_text(encoding="utf-8"))
        assessments = json.loads((ROOT / "docs/backend-research-assessments.json").read_text(encoding="utf-8"))
        provisional = json.loads((ROOT / "docs/backend-preferences-provisional.json").read_text(encoding="utf-8"))
        policy, expected = build_backend_research.build(provisional, assessments, self.baseline, research["sources"])
        # The citation ledger describes the original research. A later source
        # review may supersede one package's recommendation, but only with the
        # exact metadata from its independently pinned commit.
        for folder, record in self.reviewed_records.items():
            revision = record.get("reviewed_source_revision")
            if revision is None:
                continue
            pinned = json.loads(review_deployments.git(
                "show", f"{revision}:{record['manifest']}",
            ))["deployment_review"]
            policy["decisions"][folder].update({
                **pinned["platform_preferences"],
                "reason": pinned["preference_reason"],
                "platform_plans": pinned["platform_plans"],
            })
            # Keep the original citation ledger historical. Changed dependency
            # declarations must match both exact reviewed and research commits.
            declarations = expected["packages"][folder]["dependency_declarations"]
            historical = research["packages"][folder]["dependency_declarations"]
            self.assertEqual(declarations.keys(), historical.keys())
            for path, current in declarations.items():
                if current == historical[path]:
                    continue
                def pinned_dependencies(source_revision):
                    text = review_deployments.git("show", f"{source_revision}:{path}").decode("utf-8")
                    if path.endswith("pyproject.toml"):
                        return tomllib.loads(text).get("project", {}).get("dependencies", [])
                    if path.endswith("package.json"):
                        return json.loads(text).get("dependencies", {})
                    return text
                self.assertEqual(current, pinned_dependencies(revision), path)
                self.assertEqual(historical[path], pinned_dependencies(research["source_revision"]), path)
                declarations[path] = historical[path]
        self.assertEqual(policy, self.preferences)
        self.assertEqual(expected, research)
        self.assertEqual(research["packages"].keys(), self.baseline["packages"].keys())
        for folder, record in research["packages"].items():
            self.assertTrue(record["uncertainty"], folder)
            self.assertEqual(set(record["platforms"]), set(backend_preferences.PLATFORMS))
            self.assertTrue(record["dependency_declarations"], folder)
            for identity in record["sources"]:
                source = research["sources"][identity]
                self.assertTrue(source["retrieved"], identity)
                self.assertEqual(len(source["sha256"]), 64)
                self.assertTrue(source["url"].startswith("https://"))
            for platform, value in record["platforms"].items():
                # Research remains historical where a pinned package review
                # subsequently changed the recommendation.
                historical = assessments[folder].get(platform, provisional["decisions"][folder][platform])
                self.assertEqual(value["backend"], historical)
                self.assertTrue(value["rationale"])
                self.assertTrue(value["alternative"])
        unavailable = copy.deepcopy(research["sources"])
        unavailable["httpx"]["retrieved"] = False
        with self.assertRaises(ValueError):
            build_backend_research.build(provisional, assessments, self.baseline, unavailable)


if __name__ == "__main__":
    unittest.main()
