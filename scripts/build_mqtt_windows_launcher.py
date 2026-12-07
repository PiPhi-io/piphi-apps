"""Build the PiPhi MQTT entrypoint with the installed Windows .NET compiler.

No installer, service registration or trust changes. Sign the result with the
publisher's actual Authenticode certificate before staging a release.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--payload-integrity", type=Path,
                        help="publisher-reviewed payload-integrity.json; required for managed release assembly")
    args = parser.parse_args()
    output = args.output.absolute()
    if os.name != "nt" or output.exists() or not output.parent.is_dir():
        parser.error("use Windows and an unused output path in an existing directory")
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = Path(__file__).resolve().parents[1] / "apps/services/piphi-mqtt-broker/native/PiphiMqttLauncher.cs"
    with tempfile.TemporaryDirectory(prefix="mqtt-launcher-", dir=output.parent) as work:
        resources = []
        if args.payload_integrity:
            raw = args.payload_integrity.read_bytes()
            document = json.loads(raw)
            if document.get("schema_version") != 1 or document.get("package_id") != "piphi-mqtt-broker":
                parser.error("expected MQTT payload binding")
            resource = Path(work) / "publisher-payload-binding.txt"
            resource.write_bytes(b"PIPHI_MQTT_PAYLOAD_SHA256=" + hashlib.sha256(raw).hexdigest().encode())
            resources = [f"/resource:{resource},PiPhi.Mqtt.PublisherPayloadBinding"]
        subprocess.run([
            str(compiler), "/nologo", "/target:exe", "/platform:x64", "/optimize+",
            f"/out:{output}", *resources, str(source),
        ], check=True, timeout=60)
    print(output)


if __name__ == "__main__":
    main()
