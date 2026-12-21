import json

import httpx
import pytest

from piphi_network_aqara.cloud.client import AqaraCloudClient
from piphi_network_aqara.cloud.models import AqaraCloudCredentials, AqaraTraitInfo


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["resource", "trait"])
@pytest.mark.parametrize(("wire_time", "expected"), [
    (1710000000000, 1710000000000),
    ("1710000000000", 1710000000000),
    (" 1709999999123 ", 1709999999123),
    ("001", 1),
    ("+1710000000000", None),
    ("1_710_000_000_000", None),
    ("１７１００００００００００", None),
    ("01710000000000", None),
    ("1710000000001", None),
    (1710000000001, None),
    (1710000000000.0, None),
    (True, None),
    (0, None),
    (-1, None),
    (None, None),
])
async def test_wire_timestamp_preserves_value_but_only_dates_valid_samples(path, wire_time, expected):
    credentials = AqaraCloudCredentials(
        region="us", app_id="test", key_id="test", app_key="test", access_token="synthetic", open_id="test",
    )

    def respond(request: httpx.Request) -> httpx.Response:
        intent = json.loads(request.content)["intent"]
        if path == "resource":
            assert intent == "query.resource.value"
            result = [{"subjectId": "dev", "resourceId": "power", "value": "0", "timeStamp": wire_time}]
        else:
            assert intent == "spec.query.trait"
            result = {"data": [{
                "deviceId": "dev", "endpointId": "1", "functionCode": "Switch",
                "traitCode": "On", "value": False, "time": wire_time,
            }]}
        return httpx.Response(200, json={"code": 0, "result": result})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = AqaraCloudClient(
            http_client=http, test_api_base_url="https://test.invalid", wall_clock=lambda: 1710000000,
        )
        if path == "resource":
            sample, = await client.resource_values(credentials, subject_id="dev")
            assert sample.value == "0"
        else:
            sample, = await client.trait_values(
                credentials, device_id="dev", traits=[AqaraTraitInfo(1, "Switch", "On", readable=True)],
            )
            assert sample.endpoint_id == 1
            assert sample.value is False
    assert sample.timestamp_ms == expected
