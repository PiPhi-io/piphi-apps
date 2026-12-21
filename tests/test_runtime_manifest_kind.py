import json
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import review_deployments as review


class RuntimeManifestKindTests(unittest.TestCase):
    def test_runtime_manifests_explicitly_match_descriptors(self):
        counts = Counter()
        mismatches = []
        for descriptor in (ROOT / "apps").glob("*/*/piphi-app.json"):
            for package in json.loads(descriptor.read_bytes())["packages"]:
                kind = package["type"]
                if kind not in {"integration", "platform_service"}:
                    continue
                counts[kind] += 1
                path = descriptor.parent / package["manifest"]
                if json.loads(path.read_bytes()).get("kind") != kind:
                    mismatches.append(package["id"])
        self.assertEqual(counts, {"integration": 47, "platform_service": 11})
        self.assertFalse(mismatches, mismatches)

    def test_only_pinned_historical_omission_can_migrate(self):
        baseline = json.loads(review.BASELINE.read_bytes())
        record = baseline["packages"]["piphi-network-shelly"]
        old = json.loads(review.git("show", f"{baseline['source_revision']}:{record['manifest']}"))
        self.assertNotIn("kind", old)
        current = dict(old, kind="integration")
        with self.assertRaisesRegex(ValueError, "kind"):
            review.verify_preserved(old, record)
        review.verify_preserved(current, record)
        for change in ({"kind": None}, {"kind": "Integration"}, {"kind": "platform_service"},
                       {"version": "unreviewed"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.verify_preserved(current | change, record)
        with self.assertRaises(ValueError):
            review.verify_preserved(current, record | {"reviewed_source_revision": "a" * 40})
        altered = old | {"version": "unreviewed"}
        with self.assertRaises(ValueError):
            review.verify_preserved(
                altered | {"kind": "integration"},
                record | {"preserved_manifest_sha256": review.semantic_sha(altered)},
            )

    def test_historical_service_omission_requires_the_pinned_service_kind(self):
        baseline = json.loads(review.BASELINE.read_bytes())
        record = baseline["packages"]["piphi-android-adb-sidecar"]
        old = json.loads(review.git("show", f"{baseline['source_revision']}:{record['manifest']}"))
        self.assertNotIn("kind", old)
        review.verify_preserved(old | {"kind": "platform_service"}, record)
        with self.assertRaises(ValueError):
            review.verify_preserved(old | {"kind": "integration"}, record)
        with self.assertRaises(ValueError):
            review.verify_preserved(old | {"kind": "integration"}, record | {"kind": "integration"})

    def test_matching_digest_never_excuses_missing_or_wrong_kind(self):
        for kind in ("integration", "platform_service"):
            for manifest in ({}, {"kind": "widget"}, {"kind": kind.upper()}, {"kind": None}):
                record = {
                    "kind": kind, "manifest": "synthetic", "existing_options": None,
                    "preserved_manifest_sha256": review.semantic_sha(manifest),
                }
                with self.subTest(kind=kind, manifest=manifest), self.assertRaisesRegex(ValueError, "kind"):
                    review.verify_preserved(manifest, record)

    def test_new_package_review_cannot_reintroduce_an_omission(self):
        baseline = json.loads(review.BASELINE.read_bytes())
        folder = "piphi-network-shelly"
        record = baseline["packages"][folder]
        update = {
            "baseline_manifest_sha256": record["preserved_manifest_sha256"],
            "source_revision": baseline["source_revision"],
            "reason": "Negative test using the historical manifest without kind",
        }
        with self.assertRaisesRegex(ValueError, "kind"):
            review.reviewed_package_records({"reviewed_package_updates": {folder: update}}, baseline)
