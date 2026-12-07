"""The focused smoke must not accidentally become release publication/all-app CI."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MqttDockerAcceptanceTests(unittest.TestCase):
    def test_workflow_reuses_only_mqtt_ci_with_read_only_permissions(self):
        path = ROOT / ".github/workflows/mqtt-docker-acceptance.yml"
        workflow = path.read_text(encoding="utf-8")
        self.assertIn('branches: ["acceptance/mqtt-docker-*"]', workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("uses: ./.github/workflows/reusable-app-ci.yml", workflow)
        self.assertIn("app_path: apps/services/piphi-mqtt-broker", workflow)
        self.assertIn('node_version: "24"', workflow)
        self.assertIn("build_container: false", workflow)
        self.assertEqual(workflow.count("uses:"), 1)
        for forbidden in ("pull_request:", "secrets:", "write", "release-app", "publish", "matrix:"):
            self.assertNotIn(forbidden, workflow)

    def test_smoke_uses_current_source_version_and_revision(self):
        path = ROOT / "apps/services/piphi-mqtt-broker/tests/container-smoke.sh"
        script = path.read_text(encoding="utf-8")
        self.assertNotIn("EXPECTED_VERSION:-0.4.2", script)
        self.assertIn("EXPECTED_VERSION=", script)
        self.assertIn("package.json", script)
        self.assertIn("git rev-parse HEAD", script)


if __name__ == "__main__":
    unittest.main()
