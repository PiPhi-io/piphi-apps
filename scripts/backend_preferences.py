"""Explicit per-OS preferences; no status promotion or legacy migration."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from deployment_options import validate_platform_plans

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "docs/backend-preferences.json"
PLATFORMS = ("linux", "windows", "macos")


def validate_policy(policy, folders=None):
    if set(policy) != {"schema_version", "source_revision", "scope", "decisions"}:
        raise ValueError("Unexpected preference policy fields")
    if type(policy["schema_version"]) is not int or policy["schema_version"] != 1:
        raise ValueError("Unknown preference policy version")
    revision = policy["source_revision"]
    if not isinstance(revision, str) or len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("Preference source must be an immutable commit")
    if not isinstance(policy["scope"], str) or not policy["scope"].strip():
        raise ValueError("Preference policy needs a scope")
    decisions = policy["decisions"]
    if not isinstance(decisions, dict) or (folders is not None and decisions.keys() != folders):
        raise ValueError("Preference policy must cover exactly every integration/service")
    for decision in decisions.values():
        if not isinstance(decision, dict) or not {*PLATFORMS, "reason"} <= decision.keys() or decision.keys() - {*PLATFORMS, "reason", "platform_plans", "previous"}:
            raise ValueError("Every preference needs all three operating systems and a reason")
        if any(decision[p] not in ("native", "docker") for p in PLATFORMS):
            raise ValueError("Unknown backend preference")
        if not isinstance(decision["reason"], str) or not decision["reason"].strip() or len(decision["reason"]) > 1000:
            raise ValueError("Preference reason must be nonempty and bounded")
        if "platform_plans" in decision:
            validate_platform_plans(decision["platform_plans"])
        if "previous" in decision:
            # Exact predecessor metadata permits migration of the earlier
            # blank recommendations, never an arbitrary review overwrite.
            previous = decision["previous"]
            if not isinstance(previous, dict) or set(previous) != {*PLATFORMS, "reason"}:
                raise ValueError("Invalid predecessor preference review")
            if any(previous[p] is not None and previous[p] not in ("native", "docker") for p in PLATFORMS):
                raise ValueError("Invalid predecessor backend")
            if not isinstance(previous["reason"], str) or not previous["reason"].strip():
                raise ValueError("Predecessor needs its exact rationale")
    return policy


def load_policy(folders=None):
    return validate_policy(json.loads(POLICY.read_text(encoding="utf-8")), folders)


def apply_preferences(folder, fields, policy):
    """Only change declared preferences; never synthesize an execution backend."""
    result = copy.deepcopy(fields)
    decision = policy["decisions"][folder]
    review = result["deployment_review"]
    review.update(
        preference_source_revision=policy["source_revision"],
        platform_preferences={p: decision[p] for p in PLATFORMS},
        preference_reason=decision["reason"],
    )
    if "platform_plans" in decision:
        review["platform_plans"] = copy.deepcopy(decision["platform_plans"])
    options = result.get("deployment_options", {})
    for platform, target in options.get("platforms", {}).items():
        preferred = decision[platform]
        # Architectural intent does not invent an executable option. Retain
        # the operational preference when the target is not declared.
        if preferred in target["backends"]:
            target["preferred_backend"] = preferred
    return result


def predecessor_fields(folder, fields, policy):
    previous = policy["decisions"][folder].get("previous")
    if previous is None:
        return None
    predecessor = {**policy, "decisions": {folder: previous}}
    return apply_preferences(folder, fields, predecessor)


def provisional_fields(folder, fields):
    """Accept only the exact earlier local review, never arbitrary metadata."""
    path = ROOT / "docs/backend-preferences-provisional.json"
    if not path.exists():
        return None
    # Git may check text out as CRLF on Windows; pin content, not checkout EOL.
    raw = path.read_text(encoding="utf-8").encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != "0ba2b63c710dcc954526d0343c16ed40696cb93bcb0397cca00fb586e292de9e":
        raise ValueError("Unexpected provisional predecessor policy")
    return apply_preferences(folder, fields, validate_policy(json.loads(raw)))


def verify_preference_only_options(before, after):
    """Reject new platforms/backends, status changes and requirement edits."""
    expected = copy.deepcopy(before)
    if not isinstance(after, dict) or not isinstance(expected, dict):
        if before != after:
            raise ValueError("Preference correction cannot add/remove execution options")
        return
    for platform, value in expected.get("platforms", {}).items():
        candidate = after.get("platforms", {}).get(platform, {})
        preferred = candidate.get("preferred_backend")
        if preferred not in value["backends"]:
            raise ValueError("Preference correction must name an existing backend")
        value["preferred_backend"] = preferred
    if expected != after:
        raise ValueError("Preference correction changed eligibility or execution requirements")
