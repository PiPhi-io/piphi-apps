from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import app_tooling
import registry_proposal
import release_plan


class AppToolingTests(unittest.TestCase):
    def app_fixture(self, root: Path, *, language: str = "python") -> Path:
        path = root / "apps" / "integrations" / "example"
        path.mkdir(parents=True)
        (path / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "example",
                    "kind": "integration",
                    "version": "1.2.3",
                    "image": "ghcr.io/piphi-io/example:1.2.3",
                }
            ),
            encoding="utf-8",
        )
        (path / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (path / "piphi-app.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "slug": "example",
                    "source": {"imported_from": None},
                    "languages": [language],
                    "toolchains": {language: "stable"},
                    "ci": {
                        "enforcement": "full",
                        "commands": ["true"],
                        "build_container": True,
                    },
                    "packages": [
                        {
                            "id": "example",
                            "type": "integration",
                            "version": "1.2.3",
                            "manifest": "manifest.json",
                            "artifact": {
                                "kind": "oci",
                                "context": ".",
                                "dockerfile": "Dockerfile",
                            },
                            "publishing": {
                                "mode": "piphi_managed",
                                "environment": "release",
                                "primary": {
                                    "registry": "ghcr.io",
                                    "repository": "piphi-io/example",
                                },
                                "mirrors": [],
                            },
                            "release": {
                                "tag": "apps/{package_id}/v{version}",
                                "commands": [],
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return path

    @contextmanager
    def release_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            with patch.object(app_tooling, "ROOT", root), patch.object(
                app_tooling, "APPS_ROOT", root / "apps"
            ):
                yield path, app_tooling.load_app(path), app_tooling.read_json(path / "manifest.json")

    def test_discovery_skips_only_descriptorless_tool_caches(self) -> None:
        with self.release_fixture() as (path, _, _):
            for name in (".ruff_cache", ".pytest_cache", "__pycache__", ".mypy_cache"):
                (path.parent / name).mkdir()
            self.assertEqual(app_tooling.validate_all_apps(), (1, 1))
            self.assertEqual(app_tooling.release_plan("example", "1.2.3")["slug"], "example")
            descriptor = path.parent / ".ruff_cache" / "piphi-app.json"
            descriptor.write_text("invalid", encoding="utf-8")
            with self.assertRaisesRegex(app_tooling.AppMetadataError, "ruff_cache"):
                app_tooling.validate_all_apps()

    def test_discovery_rejects_missing_descriptors_even_for_hidden_apps(self) -> None:
        for name in ("unfinished", ".unfinished", "data"):
            with self.subTest(name=name), self.release_fixture() as (path, _, _):
                (path.parent / name).mkdir()
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "piphi-app.json"):
                    app_tooling.validate_all_apps()

    def test_changed_apps_ignore_cache_files_but_keep_unfinished_apps(self) -> None:
        with self.release_fixture() as (path, _, _):
            cache = path.parent / ".ruff_cache"
            unfinished = path.parent / "unfinished"
            cache.mkdir()
            unfinished.mkdir()
            diff = "apps/integrations/.ruff_cache/entry\napps/integrations/unfinished/README.md\n"
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, diff)):
                self.assertEqual(app_tooling.changed_app_directories("base"), [unfinished])

    def test_runtime_release_requires_explicit_id_and_version(self) -> None:
        with self.release_fixture() as (path, metadata, manifest):
            for kind in ("integration", "platform_service"):
                metadata["packages"][0]["type"] = kind
                (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                for field in ("id", "version"):
                    for value in ("missing", None, [], "wrong"):
                        invalid = manifest | {"kind": kind, field: value}
                        if value == "missing":
                            del invalid[field]
                        (path / "manifest.json").write_text(json.dumps(invalid), encoding="utf-8")
                        with self.subTest(kind=kind, field=field, value=value), self.assertRaisesRegex(
                            app_tooling.AppMetadataError, field
                        ):
                            app_tooling.release_plan("example", "1.2.3")

    def test_manifest_type_cannot_contradict_matching_kind(self) -> None:
        with self.release_fixture() as (path, _, manifest):
            for declared in ("platform_service", "widget", None, []):
                invalid = manifest | {"kind": "integration", "type": declared}
                (path / "manifest.json").write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(declared=declared), self.assertRaisesRegex(
                    app_tooling.AppMetadataError, "type"
                ):
                    app_tooling.release_plan("example", "1.2.3")

    def test_widget_and_artifact_must_agree_before_release(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            package = metadata["packages"][0]
            package["release"]["commands"] = ["true"]
            for kind, artifact in (("widget", "oci"), ("widget", "binary"), ("integration", "widget")):
                package["type"] = kind
                package["artifact"]["kind"] = artifact
                (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                with self.subTest(kind=kind, artifact=artifact), self.assertRaisesRegex(
                    app_tooling.AppMetadataError, "artifact"
                ):
                    app_tooling.release_plan("example", "1.2.3")

    def test_widget_release_requires_matching_nested_identity(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            package = metadata["packages"][0]
            package.update(id="io.piphi.example", type="widget", artifact={"kind": "widget"})
            package["release"]["commands"] = ["true"]
            (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
            identity = {"publisher_id": "io.piphi", "package_id": "example", "version": "1.2.3"}
            source = path / "manifest.json"
            source.write_text(json.dumps({"identity": identity}), encoding="utf-8")
            plan = app_tooling.release_plan("io.piphi.example", "1.2.3")
            self.assertEqual(plan["artifact_kind"], "widget")
            for invalid in (
                {"id": "io.piphi.example", "version": "1.2.3"},
                {"identity": []},
                {"identity": {}},
                {"identity": identity | {"publisher_id": "other"}},
                {"identity": identity | {"package_id": "other"}},
                {"identity": identity | {"version": "1.2.4"}},
                {"identity": identity, "kind": "integration"},
                {"identity": identity, "type": "integration"},
            ):
                source.write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(invalid=invalid), self.assertRaises(app_tooling.AppMetadataError):
                    app_tooling.release_plan("io.piphi.example", "1.2.3")

    def test_legacy_widget_version_drift_stays_static_only(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            metadata["ci"]["enforcement"] = "legacy-static"
            metadata["packages"][0].update(type="widget", artifact={"kind": "widget"})
            (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
            (path / "manifest.json").write_text('{"identity":{"version":"1.2.4"}}', encoding="utf-8")
            self.assertEqual(app_tooling.validate_all_apps(), (1, 1))
            with self.assertRaisesRegex(app_tooling.AppMetadataError, "legacy-static"):
                app_tooling.release_plan("example", "1.2.3")

    def test_release_rejects_manifest_outside_package(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            outside = path.parent / "outside.json"
            outside.write_bytes((path / "manifest.json").read_bytes())
            for name in ("../outside.json", str(outside), str(path / "manifest.json")):
                metadata["packages"][0]["manifest"] = name
                (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                with self.subTest(name=name), self.assertRaisesRegex(app_tooling.AppMetadataError, "manifest"):
                    app_tooling.release_plan("example", "1.2.3")

    def test_release_rejects_directory_link_escapes(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            outside = app_tooling.ROOT / "outside"
            outside.mkdir()
            shutil.copyfile(path / "manifest.json", outside / "manifest.json")
            link = path / "linked"
            if sys.platform == "win32":
                subprocess.run(["cmd", "/c", "mklink", "/J", link, outside], check=True, capture_output=True)
            else:
                link.symlink_to(outside, target_is_directory=True)
            (outside / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
            package = metadata["packages"][0]
            for field, name in (
                ("manifest", "linked/manifest.json"),
                ("dockerfile", "linked/Dockerfile"),
                ("context", "linked"),
                ("output", "linked/not-created/dist"),
            ):
                target = package if field == "manifest" else package["artifact"]
                with self.subTest(field=field), patch.dict(target, {field: name}):
                    (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                    with self.assertRaisesRegex(app_tooling.AppMetadataError, field):
                        app_tooling.release_plan("example", "1.2.3")

    def test_build_paths_must_be_local_and_context_must_exist(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            artifact = metadata["packages"][0]["artifact"]
            (path.parent / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
            for field, name in (
                ("dockerfile", "../Dockerfile"),
                ("dockerfile", str(path / "Dockerfile")),
                ("context", ".."),
                ("context", str(path)),
                ("context", "missing"),
                ("context", "Dockerfile"),
                ("output", "../dist"),
                ("output", r"..\dist"),
                ("output", "C:/dist"),
                ("output", str(path / "dist")),
                ("output", "."),
                ("output", None),
            ):
                with self.subTest(field=field, name=name), patch.dict(artifact, {field: name}):
                    (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                    with self.assertRaisesRegex(app_tooling.AppMetadataError, field):
                        app_tooling.release_plan("example", "1.2.3")
            (path / "build").mkdir()
            (path / "Dockerfile").rename(path / "build/Dockerfile")
            artifact.update(context="build", dockerfile="build/Dockerfile", output="new/dist")
            (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
            self.assertEqual(app_tooling.release_plan("example", "1.2.3")["output"], "new/dist")

    def test_non_oci_release_cannot_archive_outside_package(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            package = metadata["packages"][0]
            package["artifact"] = {"kind": "binary", "output": "../dist"}
            package["release"]["commands"] = ["true"]
            (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(app_tooling.AppMetadataError, "output"):
                app_tooling.release_plan("example", "1.2.3")

    def test_release_rejects_duplicate_id_even_if_later_app_is_legacy(self) -> None:
        with self.release_fixture() as (path, metadata, _):
            other = shutil.copytree(path, path.parent / "later")
            metadata["slug"] = "later"
            metadata["ci"]["enforcement"] = "legacy-static"
            (other / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaisesRegex(app_tooling.AppMetadataError, "duplicate package id"):
                app_tooling.release_plan("example", "1.2.3")

    def test_release_checks_every_oci_image_declaration(self) -> None:
        with self.release_fixture() as (path, _, manifest):
            expected = manifest["image"]
            linux = {"container": {"image": expected}}
            wrong = {"image": "ghcr.io/other/example:1.2.3"}
            source = path / "manifest.json"
            for fields in (
                {"container": wrong},
                {"container": {"image": None}},
                {"runtime": {"linux": {"container": wrong}}},
                {"runtime": {"linux": linux, "windows": {"container": wrong}}},
                {"image": expected + "@sha256:" + "a" * 64,
                 "container": {"image": expected + "@sha256:" + "b" * 64}},
            ):
                source.write_text(json.dumps(manifest | fields), encoding="utf-8")
                with self.subTest(fields=fields), self.assertRaisesRegex(app_tooling.AppMetadataError, "image"):
                    app_tooling.release_plan("example", "1.2.3")
            manifest["runtime"] = {"linux": linux}
            source.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(app_tooling.release_plan("example", "1.2.3")["artifact_kind"], "oci")

    def test_release_cannot_erase_access_with_duplicate_json_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root) / "manifest.json"
            path.write_text(
                '{"marketplace":{"access":[{"id":"lan"}],"access":[]},'
                + path.read_text(encoding="utf-8")[1:],
                encoding="utf-8",
            )
            with patch.object(app_tooling, "ROOT", root), patch.object(
                app_tooling, "APPS_ROOT", root / "apps"
            ):
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "duplicate.*access"):
                    app_tooling.release_plan("example", "1.2.3")

    def test_release_rejects_contracts_too_deep_for_core(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root) / "manifest.json"
            body = path.read_bytes()
            path.write_bytes(b'{"data":' + b"[" * 256 + b"]" * 256 + b"," + body[1:])
            with patch.object(app_tooling, "ROOT", root), patch.object(
                app_tooling, "APPS_ROOT", root / "apps"
            ):
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "nesting"):
                    app_tooling.release_plan("example", "1.2.3")

    def test_release_rejects_unrepresentable_limits(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root) / "manifest.json"
            body = path.read_text(encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root), patch.object(
                app_tooling, "APPS_ROOT", root / "apps"
            ):
                for token in ("NaN", "1e999"):
                    path.write_text('{"limit":' + token + "," + body[1:], encoding="utf-8")
                    with self.subTest(token=token), self.assertRaisesRegex(
                        app_tooling.AppMetadataError, "Non-finite"
                    ):
                        app_tooling.release_plan("example", "1.2.3")

    def test_runtime_packages_require_explicit_matching_manifest_kind(self) -> None:
        with self.release_fixture() as (path, metadata, manifest):
            del manifest["kind"]
            source = path / "manifest.json"
            for kind, other in (("integration", "platform_service"), ("platform_service", "integration")):
                metadata["packages"][0]["type"] = kind
                manifest["type"] = kind
                for enforcement in ("full", "legacy-static"):
                    metadata["ci"]["enforcement"] = enforcement
                    (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                    for fields in ({}, {"kind": None}, {"kind": other}, {"kind": "widget"}):
                        source.write_text(json.dumps(manifest | fields), encoding="utf-8")
                        with self.subTest(kind=kind, enforcement=enforcement, fields=fields):
                            with self.assertRaisesRegex(app_tooling.AppMetadataError, f"kind.*{kind}"):
                                app_tooling.validate_all_apps()
                    source.write_text(json.dumps(manifest | {"kind": kind}), encoding="utf-8")
                    self.assertEqual(app_tooling.validate_all_apps(), (1, 1))

    def test_invalid_deployment_options_fail_app_validation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            manifest_path = path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["deployment_options"] = {"schema_version": 2, "platforms": {}}
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root):
                with self.assertRaises(app_tooling.AppMetadataError):
                    app_tooling.validate_app(path)

    def test_invalid_deployment_review_fails_app_validation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            manifest_path = path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["deployment_review"] = {"evidence": "physical-device-certified"}
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root):
                with self.assertRaises(app_tooling.AppMetadataError):
                    app_tooling.validate_app(path)

    def test_validates_portable_oci_app(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            with patch.object(app_tooling, "ROOT", root):
                self.assertEqual(app_tooling.validate_app(path), 1)

    def test_unknown_language_is_allowed_with_oci_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root, language="elixir")
            with patch.object(app_tooling, "ROOT", root):
                self.assertEqual(app_tooling.validate_app(path), 1)

    def test_repository_target_rejects_mutable_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            metadata_path = path / "piphi-app.json"
            metadata = json.loads(metadata_path.read_text())
            metadata["packages"][0]["publishing"]["primary"]["repository"] = (
                "piphi-io/example:latest"
            )
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root):
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "tag or digest"):
                    app_tooling.validate_app(path)

    def test_full_oci_manifest_must_match_release_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            manifest_path = path / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["image"] = "docker.io/example/old:1.2.3"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root):
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "release target"):
                    app_tooling.validate_app(path)

    def test_release_commands_reject_runtime_kind_drift_before_writing_output(self) -> None:
        with self.release_fixture() as (path, metadata, manifest), patch.object(
            registry_proposal, "ROOT", app_tooling.ROOT
        ):
            del manifest["kind"]
            args = ["--package", "example", "--version", "1.2.3"]
            for kind, other in (("integration", "platform_service"), ("platform_service", "integration")):
                metadata["packages"][0]["type"] = kind
                (path / "piphi-app.json").write_text(json.dumps(metadata), encoding="utf-8")
                for fields in ({}, {"kind": other}):
                    (path / "manifest.json").write_text(json.dumps(manifest | fields), encoding="utf-8")
                    for command, options in (
                        (release_plan, ["--github-output"]),
                        (registry_proposal, ["--digest", "sha256:" + "a" * 64, "--output"]),
                    ):
                        output = app_tooling.ROOT / command.__name__
                        argv = [command.__name__, *args, *options, str(output)]
                        with self.subTest(kind=kind, fields=fields, command=command.__name__):
                            with patch.object(sys, "argv", argv), self.assertRaisesRegex(
                                app_tooling.AppMetadataError, f"kind.*{kind}"
                            ):
                                command.main()
                            self.assertFalse(output.exists())

    def test_namespaced_release_plan_uses_immutable_package_identity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            with (
                patch.object(app_tooling, "ROOT", root),
                patch.object(app_tooling, "APPS_ROOT", root / "apps"),
            ):
                plan = app_tooling.release_plan("example", "1.2.3")
            self.assertEqual(plan["tag"], "apps/example/v1.2.3")
            self.assertEqual(plan["image"], "ghcr.io/piphi-io/example")

    def test_release_target_allows_only_matching_tag_with_valid_digest_pin(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            manifest_path = path / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            for image, accepted in (
                ("ghcr.io/piphi-io/example:1.2.3@sha256:" + "a" * 64, True),
                ("ghcr.io/piphi-io/example:1.2.4@sha256:" + "a" * 64, False),
                ("ghcr.io/other/example:1.2.3@sha256:" + "a" * 64, False),
                ("ghcr.io/piphi-io/example:1.2.3@sha256:short", False),
                ("ghcr.io/piphi-io/example:1.2.3@sha256:" + "a" * 65, False),
                ("ghcr.io/piphi-io/example:1.2.3@sha512:" + "a" * 64, False),
                ("ghcr.io/piphi-io/example@sha256:" + "a" * 64, False),
            ):
                with self.subTest(image=image), patch.object(app_tooling, "ROOT", root):
                    manifest["image"] = image
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                    if accepted:
                        self.assertEqual(app_tooling.validate_app(path), 1)
                    else:
                        with self.assertRaisesRegex(app_tooling.AppMetadataError, "release target"):
                            app_tooling.validate_app(path)

    def test_windows_python_ci_requires_commands_and_wheel_is_planned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.app_fixture(root)
            metadata_path = path / "piphi-app.json"
            metadata = json.loads(metadata_path.read_text())
            metadata["ci"]["windows_python"] = True
            metadata["packages"][0]["artifact"]["python_wheel"] = True
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with patch.object(app_tooling, "ROOT", root):
                with self.assertRaisesRegex(app_tooling.AppMetadataError, "windows_commands"):
                    app_tooling.validate_app(path)
            metadata["ci"]["windows_commands"] = ["pdm run pytest"]
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with (
                patch.object(app_tooling, "ROOT", root),
                patch.object(app_tooling, "APPS_ROOT", root / "apps"),
            ):
                self.assertEqual(app_tooling.release_plan("example", "1.2.3")["python_wheel"], "true")


if __name__ == "__main__":
    unittest.main()
