#!/usr/bin/env python3
"""Validate the monorepo, migration baseline, and app release metadata."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app_tooling import validate_all_apps

ROOT = Path(__file__).resolve().parents[1]
INVENTORY_PATH = ROOT / "migration" / "inventory.json"
EXPECTED_COUNTS = {
    "entries": 65,
    "repositories": 60,
    "integrations": 44,
    "platform_services": 11,
    "widgets": 10,
}
MONOREPO_RETIRED_ENTRIES = {"piphi-network-eufy-security"}
MAX_FILE_SIZE = 50 * 1024 * 1024


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON file {path.relative_to(ROOT)}: {error}") from error


def validate_manifest(path: Path, entry_id: str) -> None:
    if not path.is_file():
        raise ValueError(f"imported entry {entry_id} is missing {path.relative_to(ROOT)}")
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"manifest for {entry_id} must contain a JSON object")


def validate_repository_import(repository: dict[str, Any]) -> int:
    plan = repository["import"]
    entries = repository["entries"]
    if plan["mode"] == "repository":
        destination = ROOT / plan["destination"]
        if not destination.exists():
            return 0
        for entry in entries:
            validate_manifest(destination / entry["manifest_path"], entry["id"])
        return len(entries)

    if plan["mode"] != "selected_paths":
        raise ValueError(f"unknown import mode for {repository['source_url']}")

    validated = 0
    for target in plan["targets"]:
        source_path = Path(target["source_path"])
        destination = ROOT / target["destination"]
        if not destination.exists():
            continue
        matching = [
            entry
            for entry in entries
            if Path(entry["manifest_path"]).is_relative_to(source_path)
        ]
        if len(matching) != 1:
            raise ValueError(f"selected import {source_path} must map to exactly one entry")
        entry = matching[0]
        relative_manifest = Path(entry["manifest_path"]).relative_to(source_path)
        validate_manifest(destination / relative_manifest, entry["id"])
        validated += 1
    return validated


def validate_files() -> None:
    apps = ROOT / "apps"
    if not apps.exists():
        return
    ignored_directories = {
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
    }
    for path in apps.rglob("*"):
        if ignored_directories & set(path.relative_to(apps).parts):
            continue
        if path.name == ".git" and path.is_dir():
            raise ValueError(f"nested Git repository found at {path.relative_to(ROOT)}")
        if path.is_file() and ".github/workflows" in path.as_posix():
            raise ValueError(
                f"nested workflow {path.relative_to(ROOT)} must move to the trusted root workflows"
            )
        if path.is_file() and path.stat().st_size > MAX_FILE_SIZE:
            raise ValueError(f"file exceeds 50 MiB: {path.relative_to(ROOT)}")


def main() -> None:
    inventory = read_json(INVENTORY_PATH)
    if inventory.get("schema_version") != 1:
        raise ValueError("unsupported migration inventory schema")
    if inventory.get("summary") != EXPECTED_COUNTS:
        raise ValueError("migration inventory counts do not match the registry baseline")

    repositories = inventory.get("repositories")
    if not isinstance(repositories, list) or len(repositories) != EXPECTED_COUNTS["repositories"]:
        raise ValueError("migration inventory repository list is incomplete")

    source_urls = [repository["source_url"] for repository in repositories]
    if len(source_urls) != len(set(source_urls)):
        raise ValueError("migration inventory contains duplicate source repositories")

    imported_entries = sum(validate_repository_import(repository) for repository in repositories)
    app_count, package_count = validate_all_apps()
    expected_package_count = EXPECTED_COUNTS["entries"] - len(MONOREPO_RETIRED_ENTRIES)
    # Imported registry packages are the minimum baseline. Native packages may
    # be added directly to this monorepo without changing migration history.
    if package_count < expected_package_count:
        raise ValueError(
            "app metadata does not account for every non-retired imported registry package"
        )
    validate_files()
    print(
        f"validated inventory for {EXPECTED_COUNTS['entries']} registry entries "
        f"({len(MONOREPO_RETIRED_ENTRIES)} retired from the monorepo); "
        f"{imported_entries} imported manifests and {package_count} package records "
        f"across {app_count} app directories are present"
    )


if __name__ == "__main__":
    main()
