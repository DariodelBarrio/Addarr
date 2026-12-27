"""Read-only Prowlarr diagnostics and availability regression tests."""
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from addarr.domain import ServiceError
from addarr.prowlarr import ProwlarrClient, ProwlarrConfig, ProwlarrMonitor


def config(**kwargs):
    return ProwlarrConfig(**({"url": "http://prowlarr.test/base", "api_key": "SECRET", "enabled": True} | kwargs))


async def test_indexer_state_and_safe_projection(store):
    calls = []

    def handle(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.headers["X-Api-Key"] == "SECRET"
        assert not request.url.query
        endpoint = request.url.path.removeprefix("/base/api/v1/")
        values = {
            "health": [{"type": "warning", "message": "PRIVATE-RAW"}],
            "indexer": [{"id": i, "name": f"Indexer {i}", "enable": i != 4, "fields": ["PRIVATE-RAW"]}
                        for i in range(1, 6)],
            "indexerstatus": [
                {"indexerId": 2, "disabledTill": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
                {"indexerId": 3, "mostRecentFailure": datetime.now(timezone.utc).isoformat()},
                {"indexerId": 5, "disabledTill": "bad date"},
            ],
        }
        return httpx.Response(200, json=values[endpoint])

    store.set_setting("prowlarr", config().model_dump(mode="json"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        monitor = ProwlarrMonitor(store, http)
        await monitor.tick()
        result = monitor.view()
        assert result["available"] and result["warnings"] == 1
        assert [x["state"] for x in result["indexers"]] == [
            "prowlarr_clear", "prowlarr_backoff", "prowlarr_failure", "prowlarr_disabled", "prowlarr_unknown"
        ]
        assert "PRIVATE-RAW" not in repr(result) and "SECRET" not in repr(result)
        assert len(calls) == 3
        monitor.result["checked"] = time.time() - 181
        assert monitor.view() == {"available": False}
        store.set_setting("prowlarr", config(url="http://new.test").model_dump(mode="json"))
        assert monitor.view() == {}


@pytest.mark.parametrize("response", [httpx.Response(503), httpx.Response(200, json={"wrong": "shape"}), httpx.Response(307, headers={"location": "https://other.test"})])
async def test_failure_does_not_report_success(store, response):
    calls = []
    def handle(request):
        calls.append(request.url.host)
        return response

    store.set_setting("prowlarr", config().model_dump(mode="json"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as http:
        monitor = ProwlarrMonitor(store, http)
        await monitor.tick()
        assert not monitor.view()["available"]
        assert set(calls) == {"prowlarr.test"}
        with pytest.raises(ValueError):
            await ProwlarrClient(config(), http).read("indexer/test")
        with pytest.raises(ServiceError) as error:
            await ProwlarrClient(config(), http).read("health")
        assert "SECRET" not in str(error.value)
