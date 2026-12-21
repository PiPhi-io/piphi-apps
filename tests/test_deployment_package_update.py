"""A package refresh is an explicit pinned review, never a relaxed hash check."""
import copy
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_deployments as review


def test_pinned_package_refresh_protects_every_other_package_and_future_edits():
    old = {
        "kind": "platform_service",
        "id": "piphi.service.mqtt-broker", "manifest": "apps/services/piphi-mqtt-broker/src/manifest.json",
        "preserved_manifest_sha256": "a" * 64, "source_inputs": {
            "apps/services/piphi-mqtt-broker/src/manifest.json": "b" * 64,
            "apps/services/piphi-mqtt-broker/package.json": "c" * 64,
        },
    }
    baseline = {"packages": {"piphi-mqtt-broker": old, "unrelated": {"protected": True}}}
    candidate = {
        "kind": "platform_service",
        "id": old["id"], "version": "0.5.0", "platforms": ["linux", "windows"],
        "runtime": {"windows": {"type": "container"}}, "deployment_review": {"ignored": True},
        "deployment_options": {"schema_version": 1, "platforms": {"windows": {
            "preferred_backend": "docker", "backends": {"docker": {"status": "supported"}},
        }}},
    }
    source = {old["manifest"]: json.dumps(candidate).encode(),
              "apps/services/piphi-mqtt-broker/package.json": b'{"version":"0.5.0"}'}
    policy = {"reviewed_package_updates": {"piphi-mqtt-broker": {
        "baseline_manifest_sha256": old["preserved_manifest_sha256"],
        "source_revision": "d" * 40, "reason": "Reviewed managed MQTT release source transition",
    }}}

    def git(*args):
        assert args[0] == "show"
        revision, path = args[1].split(":", 1)
        assert revision == "d" * 40
        return source[path]

    with patch.object(review, "git", side_effect=git):
        result = review.reviewed_package_records(policy, baseline)
        assert result["unrelated"] == baseline["packages"]["unrelated"]
        record = result["piphi-mqtt-broker"]
        review.verify_preserved(candidate, record, expected_options=candidate["deployment_options"])
        candidate["version"] = "0.6.0"
        with pytest.raises(ValueError, match="Unreviewed"):
            review.verify_preserved(candidate, record, expected_options=candidate["deployment_options"])
        for update in ({"source_revision": "main"}, {"baseline_manifest_sha256": "e" * 64}, {"reason": ""}):
            bad = copy.deepcopy(policy)
            bad["reviewed_package_updates"]["piphi-mqtt-broker"].update(update)
            with pytest.raises(ValueError):
                review.reviewed_package_records(bad, baseline)
