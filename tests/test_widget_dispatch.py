"""Exercise the production builder CLI offline with a throwaway Ed25519 key."""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from app_tooling import release_plan


CASES = (
    ("piphi-network-airthings", "io.piphi.airthings-air-quality", "0.1.10", "air-quality"),
    ("piphi-network-solaredge", "io.piphi.solaredge-solar-energy", "0.1.5", "solar-energy"),
)


class WidgetPlanTests(unittest.TestCase):
    def test_active_plans_match_source_and_release_tag(self):
        for slug, package, version, _ in CASES:
            with self.subTest(package=package):
                plan = release_plan(package, version)
                self.assertEqual(plan["tag"], f"apps/{package}/v{version}")
                source = ROOT / plan["app_path"] / plan["manifest"]
                self.assertEqual(json.loads(source.read_bytes())["identity"], {
                    "publisher_id": "io.piphi", "package_id": package.removeprefix("io.piphi."),
                    "version": version,
                })


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "requires widget builder dev dependencies")
class WidgetDispatchTests(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        self.public = key.public_key()
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        self.env = {name: os.environ[name] for name in ("PATH", "SystemRoot", "TEMP", "TMP")
                    if name in os.environ}
        self.env.update(
            GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
            GITHUB_REF_NAME="main", GITHUB_SHA=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            FIXTURE_KEY=base64.b64encode(pem).decode(),
        )

    def invoke(self, slug, tag, *, success, **changes):
        with tempfile.TemporaryDirectory() as tmp:
            args = [sys.executable, "scripts/build_experience.py", "--output-dir", tmp,
                    "--private-key-env", "FIXTURE_KEY"]
            if tag is not None:
                args.extend(["--release-tag", tag])
            result = subprocess.run(args, cwd=ROOT / "apps/integrations" / slug,
                                    env=self.env | changes, capture_output=True, text=True)
            if not success:
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list(Path(tmp).iterdir()), [])
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            archive, = Path(tmp).glob("*.zip")
            sidecar, = Path(tmp).glob("*.manifest.json")
            data = json.loads(sidecar.read_bytes())
            artifact = data["artifact"]
            self.assertEqual(artifact["digest"], "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest())
            signature = base64.b64decode(artifact["signature"])
            artifact["signature"] = None
            payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            self.public.verify(signature, b"piphi-widget-package-manifest-v1\0" + payload.encode())

    def test_dispatch_and_legacy_tag(self):
        for slug, package, version, experience in CASES:
            with self.subTest(package=package):
                self.invoke(slug, f"apps/{package}/v{version}", success=True)
                legacy = f"experience-{experience}-v{version}"
                self.invoke(slug, None, success=True, GITHUB_REF_NAME=legacy,
                            GITHUB_REF=f"refs/tags/{legacy}", GITHUB_EVENT_NAME="push")

    def test_release_runner_forwards_validated_tag_to_real_builder(self):
        import run_release_commands

        run = subprocess.run
        for slug, package, version, _ in CASES:
            with self.subTest(package=package), tempfile.TemporaryDirectory() as tmp:
                tag = release_plan(package, version)["tag"]
                argv = ["runner", "--package", package, "--version", version, "--release-tag", tag]

                def offline(command, **kwargs):
                    if command[0] != "pdm":
                        return run(command, **kwargs)
                    self.assertEqual(command[:3], ["pdm", "run", "python"])
                    self.assertEqual(kwargs["cwd"], ROOT / "apps/integrations" / slug)
                    return run([sys.executable, *command[3:], "--output-dir", tmp,
                                "--private-key-env", "FIXTURE_KEY"], capture_output=True, **kwargs)

                with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv), \
                        patch.object(subprocess, "run", offline):
                    run_release_commands.main()
                sidecar, = Path(tmp).glob("*.manifest.json")
                identity = json.loads(sidecar.read_bytes())["identity"]
                self.assertEqual(f"{identity['publisher_id']}.{identity['package_id']}", package)
                self.assertEqual(identity["version"], version)

    def test_unrelated_releases_never_sign(self):
        for slug, package, version, experience in CASES:
            tag = f"apps/{package}/v{version}"
            for candidate, changes in (
                (None, {}), (f"apps/io.piphi.other/v{version}", {}), (tag + "-wrong", {}),
                (None, {"GITHUB_REF_NAME": ""}),
                (None, {"GITHUB_REF_NAME": f"experience-{experience}-v{version}"}),
                (tag, {"GITHUB_REF": "refs/heads/other"}),
                (tag, {"GITHUB_REF_NAME": "other"}),
                (tag, {"GITHUB_EVENT_NAME": "push"}),
                (tag, {"GITHUB_SHA": "0" * 40}),
            ):
                with self.subTest(package=package, tag=candidate, changes=changes):
                    self.invoke(slug, candidate, success=False, **changes)
