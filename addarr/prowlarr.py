"""Read-only, administrator-scoped Prowlarr health diagnostics."""

import asyncio
import time
from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field, HttpUrl, field_validator

from .domain import ServiceError
from .store import Store


class ProwlarrConfig(BaseModel):
    url: HttpUrl
    api_key: str = Field(min_length=1, repr=False)
    enabled: bool = False

    @field_validator("url")
    @classmethod
    def plain_url(cls, value: HttpUrl) -> HttpUrl:
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("Use a base URL without credentials, query or fragment")
        return value


def utc_timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.timestamp() if date.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


class ProwlarrClient:
    """Query only health and indexer metadata; never run searches or tests."""

    def __init__(self, config: ProwlarrConfig, http: httpx.AsyncClient):
        self.config, self.http = config, http

    async def read(self, endpoint: str) -> list[dict[str, Any]]:
        if endpoint not in {"health", "indexer", "indexerstatus"}:
            raise ValueError("Only fixed diagnostics endpoints are supported")
        try:
            response = await self.http.get(
                str(self.config.url).rstrip("/") + "/api/v1/" + endpoint,
                headers={"X-Api-Key": self.config.api_key},
                follow_redirects=False, timeout=httpx.Timeout(8, connect=3),
            )
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list) or len(rows) > 5000 or any(not isinstance(x, dict) for x in rows):
                raise ValueError("Invalid diagnostics response")
            return rows
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceError("prowlarr", "Prowlarr diagnostics unavailable; check address and API key", True) from exc

    async def snapshot(self) -> dict[str, Any]:
        """Retain only safe fields; raw API responses may contain private credentials."""
        health, indexers, statuses = await asyncio.gather(
            self.read("health"), self.read("indexer"), self.read("indexerstatus")
        )
        now = time.time()
        if any(type(s.get("indexerId")) is not int for s in statuses):
            raise ServiceError("prowlarr", "Prowlarr returned invalid indexer status", True)
        lookup = {s["indexerId"]: s for s in statuses}
        items = []
        for indexer in indexers:
            iid = indexer.get("id")
            if type(iid) is not int or type(indexer.get("enable")) is not bool:
                raise ServiceError("prowlarr", "Prowlarr returned invalid indexer metadata", True)
            item = lookup.get(iid, {})
            disabled = utc_timestamp(item.get("disabledTill"))
            recent = utc_timestamp(item.get("mostRecentFailure"))
            if not indexer["enable"]:
                state = "prowlarr_disabled"
            elif item.get("disabledTill") and disabled is None:
                state = "prowlarr_unknown"
            elif disabled is not None and disabled > now:
                state = "prowlarr_backoff"
            elif recent is not None:
                state = "prowlarr_failure"
            elif item.get("mostRecentFailure"):
                state = "prowlarr_unknown"
            else:
                state = "prowlarr_clear"
            items.append({"id": iid, "name": str(indexer.get("name", iid))[:120], "state": state})
        return {
            "checked": now, "available": True, "indexers": items,
            "warnings": sum(str(h.get("type", "")).lower() == "warning" for h in health),
            "errors": sum(str(h.get("type", "")).lower() == "error" for h in health),
            "other": sum(str(h.get("type", "")).lower() not in {"warning", "error"} for h in health),
        }


class ProwlarrMonitor:
    """Maintain an in-memory snapshot; failure or stale observations are never green."""

    def __init__(self, store: Store, http: httpx.AsyncClient):
        self.store, self.http = store, http
        self.config: ProwlarrConfig | None = None
        self.result: dict[str, Any] = {}
        self.lock = asyncio.Lock()

    def view(self) -> dict[str, Any]:
        raw = self.store.setting("prowlarr", {})
        if not raw.get("enabled") or self.config is None or self.config.model_dump(mode="json") != raw:
            return {}
        if time.time() - self.result.get("checked", 0) > 180:
            return {"available": False}
        return self.result

    async def tick(self) -> None:
        async with self.lock:
            raw = self.store.setting("prowlarr", {})
            if not raw.get("enabled"):
                self.config = None
                self.result = {}
                return
            try:
                config = ProwlarrConfig.model_validate(raw)
                if self.config != config:
                    self.result = {}
                self.config = config
                result = await ProwlarrClient(config, self.http).snapshot()
            except (ServiceError, ValueError):
                self.result = {"checked": time.time(), "available": False}
                return
            if self.store.setting("prowlarr", {}) == raw:
                self.result = result
            else:
                self.result = {}

    async def run(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(60)
