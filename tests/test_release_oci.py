import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/release-app.yml"
GIT_BASH = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64

# Simulate a tag that can move between digest lookup and label inspection.
# The jq double passes through the simulated digest/revision and supplies
# the matching source and version shared by both images.
DOUBLES = r"""
gh() {
  [[ "$1 $2" == "attestation verify" ]] || return 2
  echo "$3" >> verified
  [[ "$ATTESTED_REF" == "$3" ]] || return 1
  shift 3
  while (( $# )); do
    case "$1" in
      --repo) expected="example/apps" ;;
      --signer-workflow) expected="$SIGNER" ;;
      --source-digest) expected="$ATTESTED_SHA" ;;
      --source-ref) expected="$ATTESTED_BRANCH" ;;
      --predicate-type) expected="$PREDICATE" ;;
      *) return 2 ;;
    esac
    [[ "$2" == "$expected" ]] || return 1
    shift 2
  done
}
git() {
  [[ "$*" == "rev-parse HEAD" ]] || return 2
  echo "$CHECKOUT"
}
docker() {
  [[ "$1 $2 $3" == "buildx imagetools inspect" ]] || return 2
  case "$4:$6" in
    "$IMAGE:$VERSION:"*Manifest.Digest*) echo "$TAG_DIGEST" ;;
    "$IMAGE:$VERSION:"*Config.Labels*) echo "$TAG_REVISION" ;;
    "$IMAGE@$RESUME_DIGEST:"*Config.Labels*) echo "$IMAGE_REVISION" ;;
    *) return 2 ;;
  esac
}
jq() {
  case "$2" in
    *image.source*) echo "$SOURCE" ;;
    *image.version*) echo "$VERSION" ;;
    .|*image.revision*) cat ;;
    *) return 2 ;;
  esac
}
"""


class ReleaseOciTests(unittest.TestCase):
    def resolve(self, *, accepted: bool, **changes: str) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        step = workflow.split("- name: Resolve immutable release artifact\n", 1)[1]
        script = step.split("run: |\n", 1)[1].split("\n      - ", 1)[0]
        env = dict(
            os.environ,
            IMAGE="ghcr.io/example/service",
            VERSION="1.2.3",
            SOURCE="https://github.com/example/apps",
            PUBLISH="true",
            GITHUB_SHA=SHA,
            GITHUB_REPOSITORY="example/apps",
            ATTESTED_REF=f"oci://ghcr.io/example/service@{DIGEST}",
            ATTESTED_SHA=SHA,
            ATTESTED_BRANCH="refs/heads/main",
            SIGNER="example/apps/.github/workflows/release-app.yml",
            PREDICATE="https://slsa.dev/provenance/v1",
            CHECKOUT=SHA,
            BUILT_DIGEST="",
            RESUME_DIGEST=DIGEST,
            TAG_DIGEST=DIGEST,
            IMAGE_REVISION=SHA,
            TAG_REVISION=SHA,
            GITHUB_OUTPUT="outputs",
        )
        env.update(changes)
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [str(GIT_BASH) if os.name == "nt" and GIT_BASH.exists() else "bash", "-e"],
                input=DOUBLES + textwrap.dedent(script),
                cwd=tmp,
                env=env,
                text=True,
                capture_output=True,
            )
            output = Path(tmp) / "outputs"
            if accepted:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.read_text(), f"digest={DIGEST}\nrevision={SHA}\n")
                verified = Path(tmp) / "verified"
                if env["RESUME_DIGEST"]:
                    self.assertEqual(verified.read_text(), f"oci://ghcr.io/example/service@{DIGEST}\n")
                else:
                    self.assertFalse(verified.exists())
            else:
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertFalse(output.exists())

    def test_matching_labels_cannot_replace_trusted_build_provenance(self):
        for change in (
            {"ATTESTED_REF": ""},
            {"ATTESTED_REF": "oci://ghcr.io/example/service@sha256:" + "d" * 64},
            {"ATTESTED_SHA": "c" * 40},
            {"ATTESTED_BRANCH": "refs/heads/feature"},
            {"SIGNER": "example/apps/.github/workflows/other.yml"},
            {"SIGNER": "other/apps/.github/workflows/release-app.yml"},
            {"PREDICATE": "https://spdx.dev/Document"},
        ):
            with self.subTest(change=change):
                self.resolve(accepted=False, **change)

    def test_resume_rejects_older_image(self):
        self.resolve(accepted=False, IMAGE_REVISION="c" * 40, TAG_REVISION="c" * 40)

    def test_moved_tag_cannot_substitute_matching_labels(self):
        self.resolve(accepted=False, IMAGE_REVISION="c" * 40)

    def test_moved_tag_does_not_replace_verified_digest(self):
        self.resolve(accepted=True, TAG_REVISION="c" * 40)

    def test_resume_rejects_tag_already_pointing_elsewhere(self):
        self.resolve(accepted=False, TAG_DIGEST="sha256:" + "d" * 64)

    def test_checkout_must_match_event_revision(self):
        self.resolve(accepted=False, CHECKOUT="c" * 40)

    def test_fresh_build_uses_checkout_revision(self):
        self.resolve(accepted=True, RESUME_DIGEST="", BUILT_DIGEST=DIGEST)
