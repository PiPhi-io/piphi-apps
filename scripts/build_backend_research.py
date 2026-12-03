"""Generate advisory research metadata from reviewed findings and public receipts.

No application imports, device access, builds, or downloads. Documentation
retrieval is a separate opt-in command; failures never count as evidence.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PROVISIONAL_HASH = "0ba2b63c710dcc954526d0343c16ed40696cb93bcb0397cca00fb586e292de9e"
PLATFORMS = ("linux", "windows", "macos")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def encode(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def source_receipts(directories, urls):
    receipts = {}
    for directory in directories:
        for identity, receipt in load(directory / "receipts.json").items():
            if receipt["url"] != urls.get(identity):
                continue
            if receipt["retrieved"]:
                data = (directory / f"{identity}.raw").read_bytes()
                if hashlib.sha256(data).hexdigest() != receipt["sha256"]:
                    raise ValueError(f"Snapshot hash mismatch: {identity}")
            if identity not in receipts or receipt["retrieved"]:
                receipts[identity] = receipt
    if receipts.keys() != urls.keys():
        raise ValueError("Missing source receipts")
    return receipts


def dependency_inputs(record):
    base = (ROOT / record["manifest"]).parent
    if base.name == "src":
        base = base.parent
    result = {}
    # Some historical packages contain both languages; retain both, not a
    # guessed implementation switch (notably GPS).
    for name in ("pyproject.toml", "package.json", "go.mod"):
        path = base / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if name == "pyproject.toml":
            value = tomllib.loads(text).get("project", {}).get("dependencies", [])
        elif name == "package.json":
            value = json.loads(text).get("dependencies", {})
        else:
            value = text
        result[path.relative_to(ROOT).as_posix()] = value
    return result


def build(provisional, assessments, baseline, receipts):
    if assessments.keys() != provisional["decisions"].keys() or assessments.keys() != baseline["packages"].keys():
        raise ValueError("Research must cover every package exactly once")
    policy = copy.deepcopy(provisional)
    policy["scope"] = (
        "Evidence-informed architectural recommendations, not measured universal best or OS compatibility. "
        "See docs/backend-research.json for upstream facts, inference, alternatives and gaps. "
        "Preserve eligibility, runtime dependencies and legacy launch behavior."
    )
    packages = {}
    for folder, assessment in assessments.items():
        decision = policy["decisions"][folder]
        original = provisional["decisions"][folder]
        for platform in PLATFORMS:
            decision[platform] = assessment.get(platform, original[platform])
        ids = assessment["sources"]
        if not ids or any(identity not in receipts or not receipts[identity]["retrieved"] for identity in ids):
            raise ValueError(f"Research cites unavailable evidence: {folder}")
        reason = assessment["finding"] + " Evidence: " + "; ".join(receipts[i]["url"] for i in ids[:2])
        reason += f". Inference/limits: docs/backend-research.json#{folder}; not OS qualification."
        if len(reason) > 1000:
            raise ValueError(f"Manifest reason exceeds bound: {folder}")
        decision["reason"] = reason
        old_plans = decision.get("platform_plans", {})
        plans, platforms = {}, {}
        for platform in PLATFORMS:
            backend = decision[platform]
            old = copy.deepcopy(old_plans.get(platform))
            if old:
                plan = old
            else:
                plan = {
                    "implementation_status": "source-present" if platform == "linux" else "not-implemented",
                    "approach": "",
                    "remaining_work": [],
                }
            if backend == "native":
                host = {
                    "linux": "a governed Linux host process with scoped device/network access",
                    "windows": "a Windows host process with packaged native dependencies and private state",
                    "macos": "separate Intel/Apple Silicon host builds with protected state and reviewed admission",
                }[platform]
                approach = f"Prefer {host}; no VM device forwarding."
                alternative = "A container remains an alternative where device/network isolation and forwarding can be explicitly qualified."
            else:
                approach = "Prefer the pinned Linux container stack with least-privilege access and durable private state."
                if platform != "linux":
                    approach += " Use an explicitly approved architecture-matched Linux engine; qualify host/guest routing."
                alternative = "A native host process is an alternative only after dependency packaging, lifecycle and isolation are implemented."
            if folder == "piphi-matter-js-sidecar" and platform == "windows":
                approach = (
                    "Plan a controller on a separately qualified Linux host or bridged Linux VM on the device LAN. "
                    "Windows/WSL and ordinary Docker Desktop host mode are not established Matter controller paths."
                )
                alternative = "Use a separately managed Linux controller endpoint; remote ownership/binding must be implemented explicitly."
            rationale = assessment["finding"] + " " + approach
            plan["approach"] = approach + (" Preserve the existing implementation block." if folder in {
                "piphi-network-dyson", "piphi-network-i2c", "piphi-network-spi", "piphi-network-llm-vision",
            } else "")
            plan["remaining_work"] = list(dict.fromkeys([
                *plan["remaining_work"],
                assessment["risk"],
                "Qualify packaged lifecycle, permissions, recovery and protocol fixtures before any support claim.",
            ]))
            plans[platform] = plan
            platforms[platform] = {
                "backend": backend, "rationale": rationale,
                "alternative": alternative, "implementation_plan": plan,
            }
        # Preserve precise implementation detail where the target did not change.
        for platform, old in old_plans.items():
            if original[platform] == decision[platform]:
                plans[platform]["approach"] += " " + old["approach"]
        decision["platform_plans"] = plans
        packages[folder] = {
            "sources": ids, "upstream_finding": assessment["finding"],
            "decision_kind": "PiPhi architectural inference informed by documentation and pinned source; not upstream mandate",
            "version_scope": "Dependency declarations below are unchanged. Moving upstream docs do not authorize upgrades or prove pinned-version parity.",
            "dependency_declarations": dependency_inputs(baseline["packages"][folder]),
            "uncertainty": assessment["risk"], "platforms": platforms,
        }
    research = {
        "schema_version": 1, "review_date": "2026-12-02",
        "source_revision": policy["source_revision"],
        "method": (
            "Read upstream/vendor/library documentation and local pinned entrypoints/dependencies. "
            "Prefer Linux container isolation for network services; prefer native hardware ownership and "
            "desktop host networking where packaging is feasible. Compare native packaging/lifecycle cost "
            "against container VM, device and routing cost. These are contextual design recommendations, "
            "not benchmark results, guarantees of security, or runtime compatibility certifications."
        ),
        "evidence_limits": [
            "HTTP 200 is retrieval only, not verification of a compatibility claim. JavaScript shells and failed retrievals are not substantive endpoint evidence.",
            "Version-specific evidence is used for TinyGo Bluetooth 0.14.0, Bleak 2.0.0, aioipp 0.20.0, BACpypes3 0.0.110 and sense-energy 0.14.3. Other moving documentation requires pinned-version qualification.",
            "Upstream libraries may support an OS while PiPhi still needs identity, permissions, lifecycle and packaging implementation.",
            "Matter OS requirements include stale Python wording and conflict with Windows BLE mentions in the README; no native Windows or Docker Desktop controller compatibility is inferred.",
            "Awair snapshot retrieval was forbidden and MET snapshot TLS validation failed; no certificate verification was disabled.",
            "No device, installer, application worker, runtime or upstream code was executed. No performance comparison or hardware compatibility test was performed.",
        ],
        "sources": receipts, "packages": packages,
    }
    return policy, research


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, nargs="+", required=True)
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    policy_path = ROOT / "docs/backend-preferences.json"
    provisional_path = ROOT / "docs/backend-preferences-provisional.json"
    if args.initialize:
        raw = policy_path.read_text(encoding="utf-8").encode("utf-8")
        if provisional_path.exists() or hashlib.sha256(raw).hexdigest() != PROVISIONAL_HASH:
            raise ValueError("Initialization requires the exact reviewed provisional policy")
        provisional_path.write_bytes(raw)
    raw = provisional_path.read_text(encoding="utf-8").encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != PROVISIONAL_HASH:
        raise ValueError("Unexpected provisional predecessor")
    provisional = json.loads(raw)
    urls = load(ROOT / "docs/backend-research-urls.json")
    receipts = source_receipts(args.snapshots, urls)
    policy, research = build(provisional, load(ROOT / "docs/backend-research-assessments.json"),
                             load(ROOT / "docs/deployment-baseline.json"), receipts)
    output = encode(policy)
    if policy_path.read_text(encoding="utf-8").encode("utf-8") != raw and policy_path.read_text(encoding="utf-8") != output:
        raise ValueError("Do not overwrite an unfamiliar preference policy")
    policy_path.write_text(output, encoding="utf-8", newline="\n")
    (ROOT / "docs/backend-research.json").write_text(encode(research), encoding="utf-8", newline="\n")
    print(f"Generated {len(research['packages'])} researched package recommendations")


if __name__ == "__main__":
    main()
