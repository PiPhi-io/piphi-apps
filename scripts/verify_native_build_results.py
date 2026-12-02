"""Verify build receipts and PE bytes without ever executing an application."""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def confined(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ValueError("Receipt input must be project-relative")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Receipt input escapes its root")
    return path


def verify_pe(path: Path) -> None:
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Executable has no DOS/PE header")
        offset = struct.unpack_from("<I", header, 0x3C)[0]
        stream.seek(offset)
        pe = stream.read(6)
        if pe[:4] != b"PE\x00\x00" or len(pe) != 6 or struct.unpack_from("<H", pe, 4)[0] != 0x8664:
            raise ValueError("Executable is not a Windows amd64 PE")


def verify_results(build_root: Path, repository: Path = ROOT) -> dict:
    repository = repository.resolve()
    build_root = build_root.resolve()
    catalog = json.loads((repository / "native-build-catalog.json").read_text())
    declared = {item["id"]: item for item in catalog["packages"]}
    report_path = build_root / "catalog-results.json"
    report = json.loads(report_path.read_text())
    rows = report["packages"]
    if (
        report.get("contract") != "piphi.native-binary-catalog-results.v1"
        or report.get("qualifies_runtime_or_distribution") is not False
        or len(rows) != len(declared)
        or len({item["id"] for item in rows}) != len(rows)
        or {item["id"] for item in rows} != set(declared)
        or report.get("total") != len(declared)
    ):
        raise ValueError("Build report is incomplete, duplicated or has the wrong contract")
    results = []
    failures = 0
    for row in rows:
        item = declared[row["id"]]
        result = {"id": row["id"], "disposition": item["disposition"], "status": row["status"]}
        if row["disposition"] != item["disposition"]:
            raise ValueError("Build disposition differs from current catalog")
        if item["disposition"] != "executable-candidate":
            if row["status"] != "not-an-executable-build":
                raise ValueError("Deferred package incorrectly reported as executable")
            results.append(result)
            continue
        if row["status"] != "built-unsigned-unqualified":
            if row["status"] not in {"build-failed", "prepared-environment-unavailable", "target-host-unavailable"}:
                raise ValueError("Unknown executable candidate result")
            failures += 1
            results.append(result)
            continue
        app = confined(repository, item["path"])
        profile = json.loads(confined(app, item["profile"]).read_text())
        evidence = json.loads(confined(build_root, row["evidence"]).read_text())
        plan = json.loads((build_root / item["id"] / "build-plan.json").read_text())
        if (
            evidence.get("contract") != "piphi.native-binary-build-evidence.v1"
            or evidence.get("package_id") != item["id"]
            or evidence.get("package_version") != profile["package_version"]
            or evidence.get("target") != profile["target"]
            or evidence.get("entrypoint") != profile["entrypoint"]
            or evidence.get("launch_contract") != profile["launch_contract"]
            or evidence.get("unsigned_development_only") is not True
            or evidence.get("qualifies_runtime_or_distribution") is not False
            or evidence.get("release_locked_or_complete_sbom") is not False
            or plan.get("profile") != profile
            or plan.get("source_files") != evidence.get("source_files")
            or row.get("exit_code") != 0
        ):
            raise ValueError("Build evidence differs from its declared profile/plan")
        hashes = evidence["source_files"]
        if item["profile"] not in hashes or "pyproject.toml" not in hashes or "piphi-app.json" not in hashes:
            raise ValueError("Build evidence omitted required authoring inputs")
        for source, expected in hashes.items():
            if digest(confined(app, source)) != expected:
                raise ValueError(f"Source drift for {item['id']}: {source}")
        binary = confined(build_root, item["id"] + "/" + profile["output_name"])
        binary_hash = digest(binary)
        if binary_hash != evidence["binary_sha256"] or binary_hash != row["binary_sha256"]:
            raise ValueError("Executable digest differs from build evidence")
        verify_pe(binary)
        result.update({
            "binary_sha256": binary_hash,
            "bytes": binary.stat().st_size,
            "pe_machine": "amd64",
            "source_hashes_verified": len(hashes),
            "launch_contract": profile["launch_contract"],
        })
        results.append(result)
    if failures != report.get("failed"):
        raise ValueError("Build report failure count does not match its rows")
    return {
        "contract": "piphi.native-binary-catalog-verification.v1",
        "catalog_sha256": digest(repository / "native-build-catalog.json"),
        "report_sha256": digest(report_path),
        "total": len(results),
        "built": sum(row["status"] == "built-unsigned-unqualified" for row in results),
        "unsuccessful_candidates": failures,
        "qualifies_runtime_or_distribution": False,
        "applications_executed": False,
        "packages": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = verify_results(args.build_root)
    text = json.dumps(result, indent=2) + "\n"
    if args.output:
        if args.output.resolve().is_relative_to(ROOT):
            parser.error("Write verification evidence outside the source repository")
        with args.output.open("x", encoding="utf-8") as output:
            output.write(text)
        print(f"Verified {result['total']} results: {result['built']} built, {result['unsuccessful_candidates']} unsuccessful candidates")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
