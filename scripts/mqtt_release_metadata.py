"""Prepare local MQTT SBOM/provenance; artifact metadata requires real signing.

Does not publish anything, install certificates, or change machine trust.
"""
import argparse
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlsplit
import zipfile

from package_mqtt_native import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, signed_payload_digest, require


def verify_authenticode(data, publisher):
    require(os.name == "nt", "Authenticode verification requires Windows")
    temporary = Path(os.environ["LOCALAPPDATA"]) / "Temp/opencode"
    with tempfile.TemporaryDirectory(prefix="mqtt-signature-", dir=temporary) as work:
        executable = Path(work) / "piphi-mqtt.exe"
        executable.write_bytes(data)
        environment = dict(os.environ, PIPHI_VERIFY_PATH=str(executable))
        result = subprocess.run([
            str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference='Stop';"
            "$s=Get-AuthenticodeSignature -LiteralPath $env:PIPHI_VERIFY_PATH;"
            "[pscustomobject]@{Status=$s.Status.ToString();"
            "Identity=$s.SignerCertificate.GetNameInfo('SimpleName',$false)}|ConvertTo-Json -Compress",
        ], env=environment, capture_output=True, text=True, timeout=30, check=True)
        value = json.loads(result.stdout)
        require(value.get("Status") == "Valid" and value.get("Identity") == publisher,
                "MQTT launcher signature is not valid for the requested publisher")


def documents(archive_path, *, base_url, publisher=None, signature_verifier=verify_authenticode):
    parsed = urlsplit(base_url)
    require(parsed.scheme == "https" and parsed.hostname and not any((
        parsed.username, parsed.password, parsed.query, parsed.fragment,
    )), "Use a public HTTPS release directory without credentials/query/fragment")
    require(archive_path.name == Path(archive_path.name).name and archive_path.suffix == ".zip", "Expected a native ZIP archive")
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        require(1 <= len(entries) <= MAX_FILES and len({e.filename for e in entries}) == len(entries),
                "Invalid or duplicate archive inventory")
        require(all(0 <= e.file_size <= MAX_FILE_BYTES for e in entries)
                and sum(e.file_size for e in entries) <= MAX_TOTAL_BYTES, "Archive size limit exceeded")
        payload = {entry.filename: archive.read(entry) for entry in entries}
    descriptor = json.loads(payload["piphi-runtime.json"])
    inventory = json.loads(payload["payload-integrity.json"])
    require(
        descriptor.get("runtime_contract") == "piphi.runtime-mqtt.v1"
        and descriptor.get("package_id") == "piphi-mqtt-broker"
        and descriptor.get("entrypoint") == "bin/piphi-mqtt.exe"
        and descriptor.get("source_revision") == inventory.get("source_revision")
        and descriptor.get("package_version") == inventory.get("package_version"),
        "Expected a managed MQTT descriptor with matching immutable source/version",
    )
    require(signed_payload_digest(payload["bin/piphi-mqtt.exe"]) == hashlib.sha256(payload["payload-integrity.json"]).hexdigest(),
            "Publisher payload binding mismatch")
    checksums = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in payload.items()
        if name not in {"bin/piphi-mqtt.exe", "payload-integrity.json", "bundle-manifest.json"}
    }
    require(inventory.get("files") == checksums, "Payload differs from publisher inventory")
    manifest = json.loads(payload["bundle-manifest.json"])
    require(manifest.get("platform") == "windows" and manifest.get("arch") == "x64", "Unsupported managed target")
    with archive_path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    version, revision = descriptor["package_version"], descriptor["source_revision"]
    created = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    sbom = {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"piphi-mqtt-broker-{version}-windows-x64",
        "documentNamespace": f"https://spdx.piphi.io/mqtt/{digest}",
        "creationInfo": {"created": created, "creators": ["Tool: piphi-mqtt-release-metadata"]},
        "files": [{
            "SPDXID": f"SPDXRef-File-{index}", "fileName": name,
            "checksums": [{"algorithm": "SHA256", "checksumValue": hashlib.sha256(data).hexdigest()}],
            "licenseConcluded": "NOASSERTION", "licenseInfoInFiles": ["NOASSERTION"],
            "copyrightText": "NOASSERTION",
        } for index, (name, data) in enumerate(sorted(payload.items()))],
        "documentDescribes": [f"SPDXRef-File-{index}" for index in range(len(payload))],
    }
    provenance = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": archive_path.name, "digest": {"sha256": digest}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": "https://piphi.io/build/mqtt-native-operator/v1",
                "externalParameters": {"source_revision": revision, "package_version": version},
                "internalParameters": {},
                "resolvedDependencies": [{
                    "uri": "git+https://github.com/PiPhi-io/piphi-apps",
                    "digest": {"gitCommit": revision},
                }],
            },
            "runDetails": {
                "builder": {"id": "https://piphi.io/build/mqtt-native-operator/v1"},
                "metadata": {"invocationId": f"sha256:{digest}"},
            },
        },
    }
    result = {"sbom.spdx.json": sbom, "provenance.json": provenance}
    if publisher is not None:
        signature_verifier(payload["bin/piphi-mqtt.exe"], publisher)
        root = base_url.rstrip("/")
        result["native-artifact-set.json"] = {
            "contract": "piphi.native-artifact-set.v1", "package_id": "piphi-mqtt-broker",
            "package_version": version, "source_revision": revision, "runtime_contract": "piphi.runtime-mqtt.v1",
            "artifacts": [{
                "platform": "windows", "architecture": "amd64", "format": "zip",
                "url": root + "/" + archive_path.name, "digest": "sha256:" + digest,
                "size_bytes": archive_path.stat().st_size, "entrypoint": "bin/piphi-mqtt.exe",
                "signature": {"kind": "authenticode", "identity": publisher, "verified": True},
                "sbom": root + "/sbom.spdx.json", "provenance": root + "/provenance.json",
            }],
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--base-url", required=True, help="intended public release directory; nothing is uploaded")
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--publisher", help="actual Authenticode SimpleName; omit for unsigned draft documents only")
    args = parser.parse_args()
    require(not args.output_directory.exists(), "Output directory must be new")
    result = documents(args.archive, base_url=args.base_url, publisher=args.publisher)
    args.output_directory.mkdir()
    for name, document in result.items():
        (args.output_directory / name).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files": list(result), "published": False, "provenance_attestation_signed": False}))


if __name__ == "__main__":
    main()
