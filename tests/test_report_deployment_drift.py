import io
import json
import os
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_deployment_drift as drift


def digest(data):
    return sha256(data).hexdigest()


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.original = {"id": "demo", "a~/b": [None, True]}
        self.fields = {"deployment_review": {"activation": "candidate-options"},
                       "deployment_options": {"platforms": {"windows": {
                           "preferred_backend": "native", "backends": {
                               "native": {"status": "candidate"}, "docker": {"status": "candidate"}}}}}}
        self.current = {**self.original, **self.fields, "kind": "integration"}
        self.record = {"manifest": "manifest.json", "kind": "integration",
                       "source_inputs": {"manifest.json": "unused", "Dockerfile": digest(b"old")},
                       "preserved_manifest_sha256": digest(b'{"a~/b":[null,true],"id":"demo"}')}
        self.preferences = {"main.py": digest(b"ok\n"), "Dockerfile": digest(b"new")}
        self.files = {"Dockerfile": b"new", "main.py": b"ok\r\n"}

    def compare(self):
        return drift.compare_package(self.record, self.original, self.fields, self.current,
                                     self.preferences, {"Dockerfile": digest(b"new")}, self.files.get)

    def test_kind_only_reviewed_docker_and_crlf_are_clean(self):
        self.assertFalse(self.compare()["unreviewed"])

    def test_escaped_pointer_type_change_and_missing_null(self):
        self.current["a~/b"] = []
        self.current["token"] = "never print this"
        row = self.compare()
        self.assertTrue(row["unreviewed"])
        self.assertNotIn("never print this", json.dumps(row))
        self.assertEqual(row["manifest_diffs"], [
            {"path": "/a~0~1b/0", "before_sha256": digest(b"null"), "after_sha256": None},
            {"path": "/a~0~1b/1", "before_sha256": digest(b"true"), "after_sha256": None},
            {"path": "/token", "before_sha256": None, "after_sha256": digest(b'"never print this"')},
        ])
        self.current["a~/b"] = [None, 1]
        self.assertEqual(self.compare()["manifest_diffs"][0]["after_sha256"], digest(b"1"))

    def test_preference_only_missing_and_overlapping_source_changed(self):
        del self.files["main.py"]
        self.files["Dockerfile"] = b"secret\r\n"
        row = self.compare()
        self.assertTrue(row["unreviewed"])
        self.assertEqual(row["source_diffs"], [
            {"path": "Dockerfile", "before_sha256": digest(b"new"), "after_sha256": digest(b"secret\n")},
            {"path": "main.py", "before_sha256": digest(b"ok\n"), "after_sha256": None},
        ])
        self.assertNotIn("secret", json.dumps(row))

    def test_package_revision_supersedes_docker_transition(self):
        self.record["reviewed_source_revision"] = "a" * 40
        self.preferences["Dockerfile"] = digest(b"old")
        self.assertEqual(self.compare()["source_diffs"][0]["before_sha256"], digest(b"old"))

    def test_conflicting_evidence_or_wrong_historical_blob_fails_closed(self):
        self.preferences["Dockerfile"] = digest(b"other")
        with self.assertRaises(ValueError):
            self.compare()
        self.preferences.clear()
        self.original["id"] = "other"
        with self.assertRaises(ValueError):
            self.compare()

    def test_kind_missing_or_wrong_is_not_exempt(self):
        del self.current["kind"]
        self.assertEqual(self.compare()["manifest_diffs"][0]["path"], "/kind")
        self.current["kind"] = "widget"
        self.assertTrue(self.compare()["unreviewed"])

    def test_preference_change_separate_from_eligibility(self):
        self.current = json.loads(json.dumps(self.current))
        windows = self.current["deployment_options"]["platforms"]["windows"]
        windows["preferred_backend"] = "docker"
        row = self.compare()
        self.assertTrue(row["unreviewed"])
        self.assertFalse(row["eligibility_drift"])
        self.assertFalse(row["manifest_diffs"])
        self.assertEqual(row["deployment_diffs"][0]["path"], "/deployment_options/platforms/windows/preferred_backend")
        windows["preferred_backend"] = "unknown"
        self.assertTrue(self.compare()["eligibility_drift"])
        windows["preferred_backend"] = "docker"
        windows["backends"]["native"]["status"] = "supported"
        self.assertTrue(self.compare()["eligibility_drift"])

    def test_removed_options_and_activation_change(self):
        self.current["deployment_review"] = {"activation": "reviewed-options"}
        self.assertTrue(self.compare()["eligibility_drift"])
        self.current["deployment_review"] = self.fields["deployment_review"]
        del self.current["deployment_options"]
        self.assertTrue(self.compare()["eligibility_drift"])

    def test_backend_eligibility_negative_cases(self):
        for value in (None, {}, {"native": {"status": "candidate"}},
                      {"extra": {"status": "supported"}}, {"docker": {"requirements": ["secret"]}}):
            with self.subTest(value=value):
                self.current = json.loads(json.dumps(self.current))
                self.current["deployment_options"]["platforms"]["windows"]["backends"] = value
                row = self.compare()
                self.assertTrue(row["eligibility_drift"])
                self.assertNotIn("secret", json.dumps(row))

    def test_advisory_edit_is_still_unreviewed(self):
        self.current["deployment_review"] = {"activation": "candidate-options", "notes": "secret"}
        row = self.compare()
        self.assertTrue(row["unreviewed"])
        self.assertFalse(row["eligibility_drift"])
        self.assertNotIn("secret", json.dumps(row))

    def test_baseline_only_input_and_lone_cr(self):
        self.record["source_inputs"]["extra.py"] = digest(b"ok\n")
        self.files["extra.py"] = b"ok\r"
        self.assertEqual(self.compare()["source_diffs"], [
            {"path": "extra.py", "before_sha256": digest(b"ok\n"), "after_sha256": digest(b"ok\r")},
        ])

    def test_invalid_evidence_and_unsafe_paths(self):
        self.preferences["main.py"] = "not-a-digest"
        with self.assertRaises(ValueError):
            self.compare()
        for path in ("../private", "/outside", "C:/outside", "apps\\..\\private"):
            with self.assertRaises(ValueError):
                drift.read_source(path)

    def test_output_is_unique_and_temp_confined(self):
        parent = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "opencode"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as root, \
                patch.dict(os.environ, TEMP=root):
            first = Path(drift.write_report({"unreviewed": True}))
            second = Path(drift.write_report({"unreviewed": False}))
            self.assertNotEqual(first, second)
            for path in (first, second):
                self.assertEqual(path.parent, Path(root) / "opencode")
                self.assertEqual(path.suffix, ".json")
            self.assertEqual(json.loads(first.read_bytes()), {"unreviewed": True})

    def test_invalid_inputs_return_error_without_echoing_contents(self):
        with patch.object(drift, "build_report", side_effect=ValueError("secret")), \
                patch("sys.stderr", new_callable=io.StringIO) as errors:
            self.assertEqual(drift.main(), 2)
            self.assertNotIn("secret", errors.getvalue())

    def test_cli_exit_codes(self):
        for dirty in (False, True):
            with patch.object(drift, "build_report", return_value={"unreviewed": dirty}), \
                    patch.object(drift, "write_report") as write, patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(drift.main(), int(dirty))
                write.assert_called_once_with({"unreviewed": dirty})
