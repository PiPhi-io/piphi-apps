import os


def reject_legacy_switches() -> None:
    if "PIPHI_AQARA_FAKE_API" in os.environ:
        raise RuntimeError("PIPHI_AQARA_FAKE_API is unsupported; remove it before startup.")


def runtime_port() -> int:
    port = int(os.getenv("PORT", "3671"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be between 1 and 65535")
    return port


def check_health() -> None:
    reject_legacy_switches()
    import json
    from urllib.request import ProxyHandler, build_opener

    with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{runtime_port()}/health", timeout=3) as response:
        health = json.load(response)
    if health["status"] != "ok" or health["integration"]["id"] != "aqara-open-api":
        raise SystemExit(1)
    if os.getenv("PIPHI_RUNTIME_MODE") == "managed":
        expected = os.getenv("PIPHI_CONTAINER_ID", "").strip()
        if not expected or health["runtime"]["container_id"] != expected:
            raise SystemExit(1)
