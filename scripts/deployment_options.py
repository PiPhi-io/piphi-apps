"""Dependency-free validation of the shared deployment-options v1 contract."""
from __future__ import annotations


def _object(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys():
        raise ValueError("deployment_options object is missing required fields")
    if value.keys() - set(required) - set(optional):
        raise ValueError("deployment_options has unknown fields")


def validate_deployment_options(value):
    _object(value, ("schema_version", "platforms"))
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("deployment_options schema_version must be integer 1")
    platforms = value["platforms"]
    if not isinstance(platforms, dict) or platforms.keys() - {"linux", "windows", "macos"}:
        raise ValueError("deployment_options has unsupported host platforms")
    for platform in platforms.values():
        _object(platform, ("preferred_backend", "backends"))
        preferred, backends = platform["preferred_backend"], platform["backends"]
        if not isinstance(preferred, str) or preferred not in {"native", "docker"}:
            raise ValueError("deployment_options preference must be native or docker")
        if not isinstance(backends, dict) or backends.keys() - {"native", "docker"} or preferred not in backends:
            raise ValueError("deployment_options preference must name a declared backend")
        for backend in backends.values():
            _object(backend, ("status",), ("requirements",))
            status = backend["status"]
            if not isinstance(status, str) or status not in {"candidate", "supported"}:
                raise ValueError("deployment_options status must be candidate or supported")
            requirements = backend.get("requirements", [])
            if not isinstance(requirements, list) or len(requirements) > 32:
                raise ValueError("deployment_options requirements must be a bounded array")
            if any(not isinstance(item, str) or not item.strip() or len(item) > 128 for item in requirements):
                raise ValueError("deployment_options requirement identifiers are invalid")
            if len(set(requirements)) != len(requirements):
                raise ValueError("deployment_options requirement identifiers must be unique")


def validate_platform_plans(value):
    _object(value, ("linux", "windows", "macos"))
    for plan in value.values():
        _object(plan, ("implementation_status", "approach", "remaining_work"))
        if plan["implementation_status"] not in ("not-implemented", "source-present"):
            raise ValueError("Implementation plans cannot certify runtime support")
        approach = plan["approach"]
        if not isinstance(approach, str) or not approach.strip() or len(approach) > 1000:
            raise ValueError("Implementation plans need a bounded approach")
        work = plan["remaining_work"]
        if not isinstance(work, list) or not 1 <= len(work) <= 16:
            raise ValueError("Implementation plans need bounded remaining work")
        if any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in work):
            raise ValueError("Implementation plan work items must be bounded text")
        if len(set(work)) != len(work):
            raise ValueError("Implementation plan work items must be unique")


def validate_deployment_review(value):
    _object(value, (
        "schema_version", "source_revision", "recommendation", "activation",
        "windows_backends", "requirements", "notes", "evidence",
    ), ("platform_preferences", "preference_source_revision", "preference_reason", "platform_plans"))
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("deployment_review schema_version must be integer 1")
    revision = value["source_revision"]
    if not isinstance(revision, str) or len(revision) != 40 or any(char not in "0123456789abcdef" for char in revision):
        raise ValueError("deployment_review must pin a source commit")
    categories = {"native-preferred", "docker-preferred", "either", "hardware-dependent", "implementation-blocked"}
    actions = {"candidate-options", "hardware-selection-required", "legacy-declarations-preserved", "implementation-blocked", "reviewed-options"}
    if not isinstance(value["recommendation"], str) or value["recommendation"] not in categories:
        raise ValueError("deployment_review has unknown recommendation")
    if not isinstance(value["activation"], str) or value["activation"] not in actions:
        raise ValueError("deployment_review has unknown activation")
    backends = value["windows_backends"]
    if not isinstance(backends, list) or any(item not in ("native", "docker") for item in backends):
        raise ValueError("deployment_review has invalid proposed backends")
    if len(backends) != len(set(backends)):
        raise ValueError("deployment_review has duplicate proposed backends")
    blocked = value["recommendation"] == "implementation-blocked"
    if blocked != (value["activation"] == "implementation-blocked") or (blocked and backends) or (not blocked and not backends):
        raise ValueError("deployment_review cannot bypass implementation blocks")
    if value["evidence"] != "source-review-only":
        raise ValueError("deployment_review cannot certify runtime or hardware support")
    preference_fields = {"platform_preferences", "preference_source_revision", "preference_reason"}
    present = preference_fields & value.keys()
    if present:
        if present != preference_fields:
            raise ValueError("Per-OS preference review needs choices, source revision and rationale")
        preferences = value["platform_preferences"]
        if not isinstance(preferences, dict) or set(preferences) != {"linux", "windows", "macos"}:
            raise ValueError("Preference review must cover all operating systems")
        if any(choice is not None and choice not in ("native", "docker") for choice in preferences.values()):
            raise ValueError("Unknown per-OS preference")
        revision = value["preference_source_revision"]
        if not isinstance(revision, str) or len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
            raise ValueError("Preference review must pin a source commit")
        reason = value["preference_reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("Per-OS preferences need a bounded rationale")
        if blocked and any(choice is not None for choice in preferences.values()):
            if "platform_plans" not in value:
                raise ValueError("Blocked implementations need explicit plans for architectural recommendations")
    if "platform_plans" in value:
        if not present:
            raise ValueError("Implementation plans require an architectural preference review")
        validate_platform_plans(value["platform_plans"])
        if blocked and any(plan["implementation_status"] != "not-implemented" for plan in value["platform_plans"].values()):
            raise ValueError("A blocked implementation cannot claim source-present architecture")
    notes = value["notes"]
    if not isinstance(notes, str) or not notes.strip() or len(notes) > 1000:
        raise ValueError("deployment_review requires bounded source assessment")
    # Share the existing requirement type/uniqueness/bounds checks.
    validate_deployment_options({
        "schema_version": 1, "platforms": {"windows": {
            "preferred_backend": "native", "backends": {"native": {
                "status": "candidate", "requirements": value["requirements"],
            }},
        }},
    })
