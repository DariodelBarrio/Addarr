"""Optional request-provider adapters; no downloader, filesystem, or asset access."""

import asyncio
import hashlib
import json
import math
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, HttpUrl, model_validator

from .domain import GAME_SERVICES, GameService, MediaRef, Options, SearchResult, ServiceError
from .store import Store

PREFIX = "/api/integration/seerrng/v1/"
PC_PLATFORMS = {6: ("windows", "Windows"), 3: ("linux", "Linux"), 14: ("macos", "macOS")}
STATES = {
    "accepted": "game_searching", "searching": "game_searching",
    "downloading": "downloading", "importing": "waiting_import", "available": "available",
    "failed": "failed", "cancelled": "cancelled",
}


class GameConfig(BaseModel):
    """Separate, opt-in configuration; only the provider's request key is needed."""

    kind: GameService
    url: HttpUrl
    api_key: str = Field(min_length=1, max_length=512, pattern=r"^[!-~]+$")
    enabled: bool = False
    architecture: Literal["x64", "arm64", "x86", "universal"] = "x64"

    @model_validator(mode="after")
    def base_url(self) -> "GameConfig":
        if self.url.query or self.url.fragment or self.url.username or self.url.password:
            raise ValueError("Use a base URL without credentials, query or fragment")
        return self


def invalid_response() -> ServiceError:
    return ServiceError("response", "Game provider returned an unsupported response")


def positive_id(value: Any) -> bool:
    return type(value) is int and 0 < value < 10**15


def short_string(value: Any, length: int) -> str:
    return value.strip()[:length] if isinstance(value, str) else ""


def cover(value: Any) -> str:
    """Only share an HTTPS IGDB artwork URL; never proxy arbitrary provider URLs."""
    if not isinstance(value, str) or len(value) > 1000:
        return ""
    try:
        parts = urlsplit(value)
        if (parts.scheme == "https" and parts.hostname == "images.igdb.com"
                and not parts.username and not parts.password and parts.port in (None, 443)):
            return value
    except ValueError:
        pass
    return ""


def normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


class GameClient:
    """Bounded client for the published SeerrNG v1/request-contract v2 APIs."""

    def __init__(self, config: GameConfig, store: Store, http: httpx.AsyncClient):
        self.config, self.store, self.http = config, store, http
        self.base = str(config.url).rstrip("/") + PREFIX
        # A key may belong to a different provider account. Never replay an
        # existing request into another account after a credential change.
        self.instance = hashlib.sha256(
            (self.base + "\0" + config.api_key).encode()
        ).hexdigest()[:32]

    def identity(self, ref: MediaRef) -> str:
        return f"{ref.service}:{self.instance}:{ref.external_id}:{ref.platform}:{ref.architecture or ''}"

    async def call(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                   data: Any = None) -> Any:
        """Do not follow redirects or expose remote error bodies; bound JSON reads."""
        try:
            async with asyncio.timeout(6):
                async with self.http.stream(
                    method, self.base + path, headers={"X-Api-Key": self.config.api_key},
                    params=params, json=data, timeout=httpx.Timeout(5, connect=3), follow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status in (401, 403):
                        raise ServiceError("credentials", "Game provider rejected the request key")
                    if status == 404:
                        raise ServiceError("not_found", "Game provider record or endpoint was not found")
                    if status == 429 or status >= 500:
                        raise ServiceError("unavailable", "Game provider temporarily unavailable", True)
                    if not response.is_success:
                        raise ServiceError("validation", f"Game provider rejected the operation (HTTP {status})")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > 1_048_576:
                            raise invalid_response()
                        content.extend(chunk)
                    try:
                        return json.loads(content)
                    except (ValueError, RecursionError, UnicodeError) as exc:
                        raise invalid_response() from exc
        except (httpx.RequestError, TimeoutError) as exc:
            raise ServiceError("network", "Game provider connection failed or timed out", True) from exc

    async def probe(self) -> dict[str, Any]:
        result = await self.call("GET", "ping")
        if not isinstance(result, dict):
            raise invalid_response()
        caps = result.get("capabilities")
        capability = "pcAcquisition" if self.config.kind == "questarr" else "emulationAcquisition"
        expected = "Questarr" if self.config.kind == "questarr" else "ROMarrNG"
        if (result.get("service") != expected or type(result.get("apiVersion")) is not int
                or result["apiVersion"] != 1 or type(result.get("requestContractVersion")) is not int
                or result["requestContractVersion"] != 2 or not isinstance(caps, dict)
                or caps.get(capability) is not True or caps.get("catalog") is not True):
            raise ServiceError("configuration", "Compatible game request API and catalog are required")
        return {"version": short_string(result.get("version"), 80)}

    async def platforms(self) -> dict[str, list[tuple[str, str]]]:
        """Map exact normalized catalog labels to advertised ROM systems; omit ambiguous names."""
        rows = await self.call("GET", "platforms")
        if not isinstance(rows, list) or len(rows) > 1000:
            raise invalid_response()
        result: dict[str, list[tuple[str, str]]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            slug, name = row.get("slug"), row.get("name")
            if (not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9_-]{1,60}", slug)
                    or not isinstance(name, str) or not name.strip() or len(name) > 100):
                continue
            aliases = row.get("aliases", [])
            for alias in [slug, name, *(aliases[:100] if isinstance(aliases, list) else [])]:
                if isinstance(alias, str) and normalized(alias):
                    entries = result.setdefault(normalized(alias), [])
                    if (slug, name) not in entries:
                        entries.append((slug, name))
        return result

    async def search(self, term: str, kind: str = "") -> list[SearchResult]:
        await self.probe()
        mapping = await self.platforms() if self.config.kind == "romarrng" else {}
        rows = await self.call("GET", "catalog/search", params={"q": term, "limit": 20})
        if not isinstance(rows, list):
            raise invalid_response()
        results: list[SearchResult] = []
        seen: set[tuple[int, str]] = set()
        for row in rows[:20]:
            if not isinstance(row, dict) or not positive_id(row.get("igdbId")):
                continue
            title = row.get("title")
            options = row.get("platformOptions")
            if (not isinstance(title, str) or not title.strip() or len(title) > 500
                    or not isinstance(options, list)):
                continue
            for option in options[:100]:
                if not isinstance(option, dict) or not positive_id(option.get("id")):
                    continue
                pid = option["id"]
                if self.config.kind == "questarr":
                    match = PC_PLATFORMS.get(pid)
                    media_kind: Literal["game", "rom"] = "game"
                else:
                    # Do not let a PC installer enter the ROM workflow.
                    if pid in PC_PLATFORMS:
                        continue
                    name = option.get("name")
                    matches = mapping.get(normalized(name), []) if isinstance(name, str) and len(name) <= 100 else []
                    match = matches[0] if len(matches) == 1 else None
                    media_kind = "rom"
                if not match or (row["igdbId"], match[0]) in seen:
                    continue
                seen.add((row["igdbId"], match[0]))
                results.append(SearchResult(
                    ref=MediaRef(
                        service=self.config.kind, external_id=str(row["igdbId"]), title=title,
                        kind=media_kind, platform=match[0], platform_name=(f"{match[1]} ({self.config.architecture})"
                                                       if media_kind == "game" else match[1]), platform_id=pid,
                        architecture=self.config.architecture if media_kind == "game" else None,
                    ),
                    overview=short_string(row.get("summary"), 700), image=cover(row.get("coverUrl")),
                ))
                if len(results) >= 30:
                    return results
        return results

    async def validate_options(self, options: Options) -> Options:
        if options != Options():
            raise ServiceError("validation", "Game requests use the provider's configured download policy")
        return options

    async def already_in_library(self, ref: MediaRef, options: Options) -> bool:
        # Questarr's integration lookup is title-wide, not variant-specific.
        # Let the provider reconcile acquisitions; never infer OS availability.
        if self.config.kind == "questarr":
            return False
        result = await self.call("POST", "library/lookup",
                                 data={"titles": [{"title": ref.title, "platform": ref.platform}]})
        if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
            raise invalid_response()
        return any(isinstance(item, dict) and item.get("title") == ref.title
                   and item.get("platform") == ref.platform for item in result["matches"])

    def request_key(self, remote_id: int) -> str:
        token = self.store.setting(f"game_request:{remote_id}")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ServiceError("configuration", "Game request identity is missing; review the request")
        return "addarr:" + token

    def parse_status(self, result: Any, key: str) -> tuple[str, str]:
        if (not isinstance(result, dict) or result.get("externalRequestId") != key
                or not isinstance(result.get("status"), str) or result["status"] not in STATES):
            raise invalid_response()
        status = result["status"]
        # Never invent a percentage when the provider does not supply one.
        progress = STATES[status]
        pct = result.get("percent")
        if (status == "downloading" and isinstance(pct, (float, int)) and not isinstance(pct, bool)
                and 0 <= pct <= 100 and math.isfinite(pct)):
            progress += f" · {pct:.1f}%"
        if status == "available" and result.get("deliverable") is not True:
            status, progress = "importing", "waiting_import"
        return status, progress

    async def status(self, remote_id: int) -> tuple[str, str]:
        key = self.request_key(remote_id)
        return self.parse_status(await self.call("GET", "requests/" + key), key)

    async def submit(self, request_id: int, user_id: int, ref: MediaRef, options: Options) -> int:
        """Replaying the exact external ID is safe per the v2 provider contract."""
        await self.probe()
        current = configured_game_clients(self.store, self.http).get(self.config.kind)
        if current is None or current.instance != self.instance:
            raise ServiceError("configuration", "Game provider configuration changed; review the request")
        key = self.request_key(request_id)
        payload: dict[str, Any] = {"externalRequestId": key}
        if self.config.kind == "questarr":
            payload.update(title=ref.title, igdbId=int(ref.external_id),
                           variant={"operatingSystem": ref.platform, "architecture": ref.architecture})
        else:
            payload.update(game=ref.title, platform=ref.platform, identity={
                "catalogProvider": "igdb", "catalogId": int(ref.external_id), "platformId": ref.platform_id,
            })
        status, _ = self.parse_status(await self.call("POST", "requests", data=payload), key)
        if status in ("failed", "cancelled"):
            raise ServiceError("game_terminal", "Game request failed or was cancelled; review it in the provider")
        return request_id

    async def progress(self, ref: MediaRef, options: Options, remote_id: int) -> tuple[bool, str]:
        status, progress = await self.status(remote_id)
        if status in ("failed", "cancelled"):
            raise ServiceError("game_terminal", "Game request failed or was cancelled; review it in the provider")
        return status == "available", progress


def configured_game_clients(store: Store, http: httpx.AsyncClient) -> dict[str, GameClient]:
    clients: dict[str, GameClient] = {}
    for kind in GAME_SERVICES:
        raw = store.setting(f"game_service:{kind}")
        if not isinstance(raw, dict) or raw.get("enabled") is not True:
            continue
        try:
            config = GameConfig.model_validate(raw)
        except ValueError:
            continue
        if config.kind == kind:
            clients[kind] = GameClient(config, store, http)
    return clients
