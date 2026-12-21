from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import registry_proposal


class RegistryProposalTests(unittest.TestCase):
    def test_widget_digest_alone_cannot_replace_a_reviewed_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "proposal.json"
            output.write_bytes(b"reviewed")
            app = ROOT / "apps/integrations/piphi-network-airthings"
            package = next(p for p in json.loads((app / "piphi-app.json").read_bytes())["packages"]
                           if p["type"] == "widget")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/registry_proposal.py"),
                 "--package", package["id"], "--version", package["version"],
                 "--digest", "sha256:" + "a" * 64, "--output", str(output)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--widget-dir", result.stderr)
            self.assertEqual(output.read_bytes(), b"reviewed")

    def test_invalid_digest_cannot_replace_a_reviewed_proposal(self) -> None:
        descriptor = ROOT / "apps/services/piphi-matter-js-sidecar/piphi-app.json"
        package = json.loads(descriptor.read_bytes())["packages"][0]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "proposal.json"
            output.write_bytes(b"reviewed")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/registry_proposal.py"),
                 "--package", package["id"], "--version", package["version"],
                 "--digest", "sha256:missing", "--output", str(output)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--digest", result.stderr)
            self.assertEqual(output.read_bytes(), b"reviewed")

    def test_proposal_uses_selected_package_type_for_each_release_kind(self) -> None:
        digest = "sha256:" + "a" * 64
        cases = [
            ("services/piphi-matter-js-sidecar", "platform_service"),
            ("integrations/piphi-network-airthings", "integration"),
        ]
        for app, kind in cases:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                descriptor = ROOT / "apps" / app / "piphi-app.json"
                packages = json.loads(descriptor.read_text(encoding="utf-8"))["packages"]
                package = next(p for p in packages if p["type"] == kind)
                output = Path(tmp) / "proposal.json"
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts" / "registry_proposal.py"),
                        "--package", package["id"],
                        "--version", package["version"],
                        "--digest", digest,
                        "--output", str(output),
                    ],
                    check=True,
                )
                proposal = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(proposal["id"], package["id"])
                self.assertEqual(proposal.get("kind"), kind)
                self.assertTrue(proposal["image"])
                self.assertEqual(proposal["digest"], digest)
                self.assertNotIn("artifact", proposal)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "requires widget builder dev dependencies")
class WidgetEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist = Path(temp.name) / "dist"
        self.output = Path(temp.name) / "proposal.json"
        self.output.write_bytes(b"reviewed")
        app = ROOT / "apps/integrations/piphi-network-airthings"
        self.package = next(p for p in json.loads((app / "piphi-app.json").read_bytes())["packages"]
                            if p["type"] == "widget")
        builder = runpy.run_path(str(app / "scripts/build_experience.py"))
        log = io.StringIO()
        with redirect_stdout(log):
            self.archive, self.manifest = builder["build"](
                self.dist, check=True, env_name="UNUSED", key_id="piphi-release-1"
            )
        self.key = log.getvalue().split("publisher_public_key=")[1].strip()
        self.digest = "sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def propose(self, *, digest=None, trust_fixture=True):
        import widget_release

        args = ["registry_proposal", "--package", self.package["id"],
                "--version", self.package["version"], "--digest", digest or self.digest,
                "--widget-dir", str(self.dist), "--output", str(self.output)]
        keys = {"piphi-release-1": self.key} if trust_fixture else {}
        with patch.dict(widget_release.PUBLIC_KEYS, keys), patch.object(sys, "argv", args):
            registry_proposal.main()

    def reject(self, message, **kwargs):
        errors = io.StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit):
            self.propose(**kwargs)
        self.assertIn(message, errors.getvalue())
        self.assertEqual(self.output.read_bytes(), b"reviewed")

    def test_actual_builder_pair_and_exact_archive_digest(self):
        self.propose()
        proposal = json.loads(self.output.read_bytes())
        self.assertEqual(proposal["id"], self.package["id"])
        self.assertEqual(proposal["kind"], "widget")
        self.assertEqual(proposal["artifact"], {
            "release_asset": self.archive.name, "manifest_asset": self.manifest.name,
            "integrity": self.digest,
        })
        self.assertNotIn("image", proposal)
        self.assertNotIn("digest", proposal)

    def test_untrusted_signature_wrong_digest_and_tampered_zip(self):
        self.reject("signature", trust_fixture=False)
        self.reject("digest", digest="sha256:" + "0" * 64)
        self.archive.write_bytes(self.archive.read_bytes() + b"!")
        self.reject("digest", digest="sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def test_solaredge_source_version_drift_is_rejected_even_for_a_signed_pair(self):
        import widget_release

        app = ROOT / "apps/integrations/piphi-network-solaredge"
        package = next(p for p in json.loads((app / "piphi-app.json").read_bytes())["packages"]
                       if p["type"] == "widget")
        builder = runpy.run_path(str(app / "scripts/build_experience.py"))
        dist = self.dist.parent / "solar"
        with redirect_stdout(io.StringIO()):
            archive, manifest = builder["build"](
                dist, check=True, env_name="UNUSED", key_id="piphi-release-1"
            )
        version = json.loads(manifest.read_bytes())["identity"]["version"]
        stale = package | {"version": version + "-stale"}
        digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "source identity"):
            widget_release.widget_artifact(dist, app / package["manifest"], stale, digest)

    def test_widget_release_rejects_nonfinite_and_overdeep_metadata(self):
        original = self.manifest.read_bytes()
        for value, error in ((b"1e999", "Non-finite"), (b"[" * 256 + b"]" * 256, "nesting")):
            with self.subTest(error=error):
                self.manifest.write_bytes(b'{"extra":' + value + b"," + original[1:])
                self.reject(error)

    def test_duplicate_manifest_keys_and_non_zip_bytes(self):
        original = self.manifest.read_bytes()
        self.manifest.write_bytes(b'{"identity":{},' + original[1:])
        self.reject("duplicate")
        self.archive.write_bytes(b"outer tgz")
        digest = "sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest()
        data = json.loads(original)
        data["artifact"].update(digest=digest, size_bytes=self.archive.stat().st_size)
        self.manifest.write_text(json.dumps(data))
        self.reject("zip file", digest=digest)

    def test_extra_missing_or_misnamed_assets(self):
        for name in ("other.zip", "other.manifest.json", "bundle.tgz"):
            extra = self.dist / name
            extra.touch()
            self.reject("pair")
            extra.unlink()
        self.manifest.rename(self.dist / "wrong.manifest.json")
        self.reject("pair")
        self.archive.unlink()
        self.reject("pair")

    def test_manifest_identity_and_artifact_mismatches(self):
        original = self.manifest.read_bytes()
        for section, field, value, error in (
            ("identity", "publisher_id", "other", "identity"),
            ("identity", "package_id", "other", "identity"),
            ("identity", "version", "1.2.3", "identity"),
            ("artifact", "size_bytes", 1, "size"),
            ("artifact", "media_type", "application/gzip", "media"),
            ("artifact", "signature", None, "signature"),
            ("artifact", "key_id", "other", "key"),
        ):
            with self.subTest(field=field):
                data = json.loads(original)
                data[section][field] = value
                self.manifest.write_text(json.dumps(data))
                self.reject(error)

    def test_matching_hash_cannot_disguise_wrong_archive_content(self):
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("package.source.json", '{"identity":{}}')
        data = json.loads(self.manifest.read_bytes())
        digest = "sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest()
        data["artifact"].update(digest=digest, size_bytes=self.archive.stat().st_size)
        self.manifest.write_text(json.dumps(data))
        self.reject("source", digest=digest)
