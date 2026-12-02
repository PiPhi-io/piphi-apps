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
