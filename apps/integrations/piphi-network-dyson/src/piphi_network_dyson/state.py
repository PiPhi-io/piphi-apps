from fastapi import HTTPException
from piphi_runtime_kit_python import RuntimeConfig, create_runtime_starter

from .contract import UNSUPPORTED
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
config_sync = starter.config_sync


async def apply_config(_config: RuntimeConfig) -> None:
    raise HTTPException(status_code=501, detail=UNSUPPORTED)


async def remove_config(config_id: str) -> bool:
    return registry.remove(config_id) is not None
