import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import generate_app_metadata as generator


class GenerateAppMetadataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repositories = []
        self.registry = []

    def add_app(self, slug, image, version="0.2.0"):
        destination = f"apps/integrations/{slug}"
        path = self.root / destination
        path.mkdir(parents=True)
        (path / "Dockerfile").touch()
        (path / "manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")
        self.repositories.append({
            "source_url": f"https://example.org/{slug}",
            "import": {"mode": "repository", "destination": destination},
            "entries": [{"id": slug, "type": "integration", "version": version,
                         "manifest_path": "manifest.json"}],
        })
        self.registry.append({"id": slug, "image": image})
        return path / "piphi-app.json"

    def generate(self):
        inventory = self.root / "inventory.json"
        registry = self.root / "registry.json"
        inventory.write_text(json.dumps({"repositories": self.repositories}), encoding="utf-8")
        registry.write_text(json.dumps(self.registry), encoding="utf-8")
        args = ["generate_app_metadata.py", "--inventory", str(inventory), "--registry", str(registry)]
        with patch.object(generator, "ROOT", self.root), patch.object(sys, "argv", args):
            generator.main()

    def test_refresh_never_promotes_external_waste_collection(self):
        slug = "piphi-network-waste-collection"
        descriptor = self.add_app(slug, f"ghcr.io/piphi-io/{slug}:0.2.0")
        original = (ROOT / "apps/integrations" / slug / "piphi-app.json").read_bytes()
        descriptor.write_bytes(original)
        self.generate()
        self.assertEqual(json.loads(descriptor.read_bytes())["packages"][0]["publishing"]["mode"], "external")
        self.assertEqual(descriptor.read_bytes(), original)

    def test_refresh_preserves_legacy_target_while_bootstrapping_missing_app(self):
        slug = "piphi-network-dyson"
        descriptor = self.add_app(slug, "docker.io/piphinetwork/piphi-network-dyson:0.1.0", "0.1.0")
        original = (ROOT / "apps/integrations" / slug / "piphi-app.json").read_bytes()
        descriptor.write_bytes(original)
        new = self.add_app("new-app", "ghcr.io/example/new-app:0.2.0")
        self.generate()
        self.assertEqual(descriptor.read_bytes(), original)
        self.assertEqual(json.loads(new.read_bytes())["packages"][0]["id"], "new-app")
