from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from ..runtime_auth import check_scope, managed_credentials
from ..schemas import DeviceConfig
from ..solaredge_client import SolarEdgeAuthenticationError, SolarEdgeClientError
from ..state import apply_config, oauth_client, remove_config, solaredge_service

router = APIRouter(tags=["oauth"])


class OAuthStartRequest(BaseModel):
    config_id: str = Field(min_length=1, max_length=128)
    container_id: str = Field(min_length=1, max_length=128, validation_alias=AliasChoices("container_id", "containerId"))


@router.post("/oauth/start")
async def oauth_start(payload: OAuthStartRequest) -> dict[str, Any]:
    if payload.container_id != managed_credentials()[0]:
        raise HTTPException(status_code=401, detail="Runtime container scope does not match OAuth request")
    try:
        authorization_url, state = oauth_client.begin(
            config_id=payload.config_id,
            container_id=payload.container_id,
        )
    except SolarEdgeClientError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "authorization_url": authorization_url,
        "state_expires_in": 600,
        "site_selection": "SolarEdge prompts the owner to select exactly one site.",
        "state_fingerprint": state[:8],
    }


@router.get("/oauth/callback")
async def oauth_callback(
    request: Request,
    code: str = Query(min_length=1),
    state: str = Query(min_length=1),
    site_id: int = Query(gt=0),
) -> dict[str, Any]:
    container, _ = managed_credentials()
    check_scope(request.query_params.multi_items(), container)
    try:
        grant = await oauth_client.complete(state=state, code=code, site_id=site_id, container_id=container)
        await apply_config(DeviceConfig(
            id=grant.config_id,
            config_id=grant.config_id,
            container_id=grant.container_id,
            site_id=grant.site_id,
            access_token=grant.tokens.access_token,
            refresh_token=grant.tokens.refresh_token,
            token_expires_at=grant.tokens.expires_at,
        ))
    except SolarEdgeAuthenticationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SolarEdgeClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "config_id": grant.config_id, "site_connected": True}


@router.post("/oauth/revoke/{config_id}")
async def oauth_revoke(config_id: str) -> dict[str, Any]:
    session = solaredge_service._active.get(config_id)
    if session is None:
        raise HTTPException(status_code=404, detail="SolarEdge configuration not found")
    await oauth_client.revoke(session.config.secret_access_token())
    removed = await remove_config(config_id)
    return {"ok": removed, "config_id": config_id, "revoked": removed}
