from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

from ..ble_models import Matcher
from ..gateway import MAX_REPLAY_LIMIT, ScannerUnavailable, gateway
from ..runtime_auth import CONTAINER, TOKEN, provisioned_pair

router = APIRouter(prefix="/v1/ble", tags=["ble"])
CONSUMER_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")


class MatcherRequest(BaseModel):
    device_handles: list[str] = Field(default_factory=list, max_length=128)
    manufacturer_ids: list[int] = Field(default_factory=list, max_length=64)
    service_uuids: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("manufacturer_ids")
    @classmethod
    def valid_manufacturer_ids(cls, value: list[int]) -> list[int]:
        if any(item < 0 or item > 65535 for item in value):
            raise ValueError("manufacturer IDs must be between 0 and 65535")
        return value

    @field_validator("service_uuids")
    @classmethod
    def valid_service_uuids(cls, value: list[str]) -> list[str]:
        if any(not item or len(item) > 64 for item in value):
            raise ValueError("service UUID matchers must contain 1 to 64 characters")
        return value

    @field_validator("device_handles")
    @classmethod
    def valid_device_handles(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"ble_[0-9a-f]{32}", item) for item in value):
            raise ValueError("device handle matchers must use the opaque ble_ format")
        return value


class ConsumerRequest(BaseModel):
    schema_version: Literal["piphi.ble.consumer.v1"] = "piphi.ble.consumer.v1"
    matcher: MatcherRequest
    scan_mode: Literal["auto", "active", "passive"] = "passive"
    queue_capacity: int = Field(default=128, ge=1, le=1024)
    bind_keys: dict[str, str] = Field(default_factory=dict, max_length=128)

    @field_validator("bind_keys")
    @classmethod
    def valid_bind_keys(cls, value: dict[str, str]) -> dict[str, str]:
        if any(
            not re.fullmatch(r"ble_[0-9a-f]{32}", handle)
            or not re.fullmatch(r"[0-9a-fA-F]{32}", key)
            for handle, key in value.items()
        ):
            raise ValueError("bind keys require opaque handles and 16-byte hexadecimal values")
        return {handle: key.lower() for handle, key in value.items()}


async def _consumer_token(request: Request) -> str:
    provisioned_pair()
    values = request.headers.getlist("authorization")
    if (
        len(values) != 1 or not values[0].startswith("Bearer ")
        or any(name in request.headers for name in (TOKEN, CONTAINER, "x-piphi-container-id"))
    ):
        raise HTTPException(status_code=401, detail="bearer authorization required")
    token = values[0][7:]
    if not re.fullmatch(r"[!-~]{16,256}", token) or "," in token:
        raise HTTPException(status_code=401, detail="invalid consumer bearer token")
    return token


def _consumer_id(value: str) -> str:
    if not CONSUMER_ID.fullmatch(value):
        raise HTTPException(status_code=422, detail="invalid consumer_id")
    return value


def _consumer(consumer_id: str, token: str):
    try:
        return gateway.authorize(_consumer_id(consumer_id), token)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.put("/consumers/{consumer_id}")
async def put_consumer(consumer_id: str, request: ConsumerRequest, token: str = Depends(_consumer_token)):
    consumer_id = _consumer_id(consumer_id)
    matcher = Matcher(
        frozenset(request.matcher.device_handles),
        frozenset(request.matcher.manufacturer_ids),
        frozenset(item.lower() for item in request.matcher.service_uuids),
    )
    try:
        consumer = await gateway.register(
            consumer_id,
            token,
            matcher,
            request.scan_mode,
            request.queue_capacity,
            bind_keys={handle: bytes.fromhex(key) for handle, key in request.bind_keys.items()},
        )
    except ScannerUnavailable as exc:
        raise HTTPException(status_code=503, detail="BLE scanner unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"consumer_id": consumer.consumer_id, "scan_mode": consumer.mode,
            "queue_capacity": consumer.capacity, "effective_scan_mode": gateway.plan(),
            "contract_version": 1,
            "capabilities": ["opaque_identity", "bounded_replay", "bthome_bind_key"]}


@router.delete("/consumers/{consumer_id}", status_code=204)
async def delete_consumer(consumer_id: str, token: str = Depends(_consumer_token)):
    try:
        await gateway.unregister(_consumer_id(consumer_id), token)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return Response(status_code=204)


@router.get("/observations/{consumer_id}")
async def observations(
    consumer_id: str,
    after: int = Query(default=0, ge=0, le=9_223_372_036_854_775_807),
    limit: int = Query(default=100, ge=1, le=MAX_REPLAY_LIMIT),
    token: str = Depends(_consumer_token),
):
    consumer = _consumer(consumer_id, token)
    items = gateway.observations(consumer, after, limit)
    cursor = items[-1]["sequence"] if items else after
    return {"consumer_id": consumer_id, "observations": items,
            "cursor": cursor, "gap": gateway.cursor_gap(consumer, after),
            "receiver_healthy": gateway.receiver_healthy}


@router.get("/snapshot/{consumer_id}")
async def snapshot(consumer_id: str, token: str = Depends(_consumer_token)):
    consumer = _consumer(consumer_id, token)
    return {
        "consumer_id": consumer_id,
        "observations": gateway.snapshot(consumer),
        "cursor": gateway.sequence,
        "gap": False,
        "receiver_healthy": gateway.receiver_healthy,
        "topology_revision": 1,
        "receivers": [{
            "receiver_id": gateway.receiver_id,
            "receiver_kind": gateway.scanner.receiver_kind,
            "healthy": gateway.receiver_healthy,
        }],
    }
