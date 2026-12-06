import hashlib
import json
from pathlib import Path
import struct
import sys
from unittest.mock import Mock
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mqtt_release_metadata as release


@pytest.fixture
def archive(tmp_path):
    descriptor = {
        "runtime_contract": "piphi.runtime-mqtt.v1", "package_id": "piphi-mqtt-broker",
        "package_version": "0.5.0", "source_revision": "a" * 40, "entrypoint": "bin/piphi-mqtt.exe",
    }
    files = {"app/worker.js": b"approved source", "piphi-runtime.json": json.dumps(descriptor).encode()}
    binding = json.dumps({
        "source_revision": descriptor["source_revision"], "package_version": "0.5.0",
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }).encode()
    pe = bytearray(1024)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 60, 64)
    pe[64:68] = b"PE\0\0"
    struct.pack_into("<H", pe, 70, 1)
    struct.pack_into("<H", pe, 84, 240)
    struct.pack_into("<H", pe, 88, 0x20B)
    pe[328:336] = b".text\0\0\0"
    struct.pack_into("<II", pe, 344, 512, 512)
    marker = b"PIPHI_MQTT_PAYLOAD_SHA256=" + hashlib.sha256(binding).hexdigest().encode()
    pe[512:512 + len(marker)] = marker
    files.update({
        "payload-integrity.json": binding, "bin/piphi-mqtt.exe": bytes(pe),
        "bundle-manifest.json": b'{"platform":"windows","arch":"x64"}',
    })
    path = tmp_path / "mqtt-windows-x64.zip"
    with zipfile.ZipFile(path, "w") as output:
        for name, data in files.items():
            output.writestr(name, data)
    return path


def test_unsigned_draft_cannot_emit_verified_artifact_set(archive):
    verifier = Mock(side_effect=AssertionError("unsigned draft must not verify or claim signing"))
    result = release.documents(archive, base_url="https://example.test/releases", signature_verifier=verifier)
    assert set(result) == {"sbom.spdx.json", "provenance.json"}
    assert result["sbom.spdx.json"]["spdxVersion"] == "SPDX-2.3"
    assert result["provenance.json"]["subject"][0]["digest"]["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    verifier.assert_not_called()


def test_actual_verifier_must_accept_requested_publisher_before_artifact_metadata(archive):
    verifier = Mock(side_effect=ValueError("signature rejected"))
    with pytest.raises(ValueError, match="signature rejected"):
        release.documents(archive, base_url="https://example.test/releases", publisher="Fixture publisher",
                          signature_verifier=verifier)
    verifier.side_effect = None  # explicit signature boundary fixture, not actual signing evidence
    result = release.documents(archive, base_url="https://example.test/releases", publisher="Fixture publisher",
                               signature_verifier=verifier)
    artifact = result["native-artifact-set.json"]["artifacts"][0]
    assert artifact["signature"]["identity"] == "Fixture publisher"
    assert artifact["digest"] == "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()


def test_altered_payload_and_private_release_urls_are_rejected(archive):
    for url in ("http://example.test", "https://user:secret@example.test", "https://example.test?token=secret"):
        with pytest.raises(ValueError):
            release.documents(archive, base_url=url)
    with zipfile.ZipFile(archive, "a") as output:
        output.writestr("app/extra.js", b"unapproved")
    with pytest.raises(ValueError, match="publisher inventory"):
        release.documents(archive, base_url="https://example.test")
