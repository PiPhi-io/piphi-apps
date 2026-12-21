from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_container_declares_release_provenance() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert 'org.opencontainers.image.source="${SOURCE_REPOSITORY}"' in dockerfile
    assert 'org.opencontainers.image.revision="${SOURCE_REVISION}"' in dockerfile
    assert 'org.opencontainers.image.version="${RELEASE_VERSION}"' in dockerfile
    assert 'io.piphi.contract.manifest-sha256="${MANIFEST_SHA256}"' in dockerfile
    assert 'io.piphi.contract.behaviors-sha256="${BEHAVIORS_SHA256}"' in dockerfile


def test_container_declares_non_root_writable_state() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "useradd --create-home --uid 10001 piphi" in dockerfile
    assert "chown -R piphi:piphi /app" in dockerfile
    assert 'VOLUME ["/app/data"]' in dockerfile
    assert "USER piphi" in dockerfile
    assert "127.0.0.1:{runtime_port()}/ready" in dockerfile
