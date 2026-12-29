"""Read-only qBittorrent Web API integration, scoped to Arr download hashes."""

import hashlib
import json
import math
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field, HttpUrl, field_validator

from .domain import ServiceError


class QbittorrentConfig(BaseModel):
    """Optional instance with explicit Arr client mappings; credentials are private."""

    url: HttpUrl
    username: str = Field(min_length=1)
    password: str = Field(min_length=1, repr=False)
    enabled: bool = False
    mappings: dict[str, int] = Field(default_factory=dict)

    @field_validator("url")
    @classmethod
    def plain_url(cls, value: HttpUrl) -> HttpUrl:
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("Use a URL without credentials, query or fragment")
        return value

    @property
    def instance(self) -> str:
        # Distinguish providers and invalidate associations when mappings change.
        identity = json.dumps([str(self.url).rstrip("/"), self.mappings], sort_keys=True)
        return hashlib.sha256(("qbittorrent:" + identity).encode()).hexdigest()[:16]


def torrent_hash(value: Any) -> str | None:
    """Accept only a complete hexadecimal info hash, not titles or arbitrary IDs."""
    if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", value):
        return value.lower()
    return None


def metric(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if math.isfinite(x) and x >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def metrics(row: dict[str, Any]) -> tuple[str, float | None, float | None, str]:
    """Normalize state and per-torrent metrics; completion is not media import."""
    state = str(row.get("state", "")).lower()
    phase = {
        "downloading": "downloading", "stalleddl": "download_stalled",
        "forceddl": "downloading", "metadl": "download_queued", "forcedmetadl": "download_queued",
        "queueddl": "download_queued", "pauseddl": "download_paused", "stoppeddl": "download_paused",
        "checkingdl": "download_checking", "checkingup": "download_checking",
        "checkingresumedata": "download_checking", "moving": "download_extracting",
        "allocating": "download_queued", "error": "download_failed", "missingfiles": "download_failed",
        "uploading": "waiting_import", "stalledup": "waiting_import",
        "forcedup": "waiting_import", "queuedup": "waiting_import",
        "pausedup": "waiting_import", "stoppedup": "waiting_import",
    }.get(state, "download_unknown")
    progress = metric(row.get("progress"))
    percent = progress * 100 if progress is not None and progress <= 1 else None
    remaining = metric(row.get("amount_left"))
    eta = metric(row.get("eta"))
    # qBittorrent uses a large sentinel for infinite/unknown ETA.
    seconds = int(eta) if eta is not None and eta < 8640000 and phase == "downloading" else None
    label = "" if seconds is None else f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    if phase == "download_unknown":
        return phase, None, None, ""
    return phase, percent, remaining / 1_000_000 if remaining is not None else None, label


class QbittorrentClient:
    """Authenticate and read torrent info only; reuse a dedicated HTTP client."""

    def __init__(self, config: QbittorrentConfig, http: httpx.AsyncClient):
        self.config, self.http = config, http
        self.base = str(config.url).rstrip("/")
        self.instance = config.instance
        url = httpx.URL(self.base)
        self.origin = f"{url.scheme}://{url.netloc.decode()}"
        self.sid = ""
        self.cookie_name = ""
        self.retry_after = 0.0

    def headers(self) -> dict[str, str]:
        # Explicit Cookie prevents ambient cookie reuse when a service URL changes.
        cookie = f"{self.cookie_name}={self.sid}" if self.sid else ""
        return {"Origin": self.origin, "Referer": self.base + "/", "Cookie": cookie}

    async def login(self) -> None:
        if time.monotonic() < self.retry_after:
            raise ServiceError("qbittorrent", "qBittorrent authentication temporarily unavailable", True)
        self.sid = ""
        self.cookie_name = ""
        try:
            response = await self.http.post(
                self.base + "/api/v2/auth/login",
                data={"username": self.config.username, "password": self.config.password},
                headers=self.headers(), timeout=httpx.Timeout(15, connect=5), follow_redirects=False,
            )
            response.raise_for_status()
            # Before 5.2, login returns 200 with "Ok."; newer versions return 204.
            success = (response.status_code == 200 and response.text.strip() == "Ok.") or (
                response.status_code == 204 and not response.content
            )
            # Reuse the server-issued name (SID, QBT_SID_<port>, or configured name).
            # Require one unambiguous, header-safe cookie from this login response.
            cookies = list(response.cookies.jar)
            if not success or len(cookies) != 1:
                raise ValueError("Invalid authentication response")
            name, sid = cookies[0].name, cookies[0].value
            if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", name) or not sid or not re.fullmatch(
                r"[A-Za-z0-9._~+/-]+={0,2}", sid
            ):
                raise ValueError("Invalid authentication response")
            self.cookie_name, self.sid = name, sid
        except (httpx.HTTPError, ValueError) as exc:
            self.retry_after = time.monotonic() + 60
            raise ServiceError("qbittorrent", "qBittorrent authentication failed; check its address and credentials", True) from exc

    async def probe(self) -> None:
        """Verify credentials and Web API without listing or changing torrents."""
        await self.login()
        try:
            response = await self.http.get(
                self.base + "/api/v2/app/version", headers=self.headers(),
                timeout=httpx.Timeout(15, connect=5), follow_redirects=False,
            )
            response.raise_for_status()
            if not re.fullmatch(r"v?[0-9]+[.][0-9]+[A-Za-z0-9._+-]*", response.text.strip()):
                raise ValueError("Invalid qBittorrent version")
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceError("qbittorrent", "qBittorrent Web API is unavailable", True) from exc

    async def jobs(self, ids: set[str]) -> dict[str, dict[str, Any]]:
        """Request only selected hashes in bounded batches; never mutate torrents."""
        hashes = sorted({h for value in ids if (h := torrent_hash(value)) is not None})
        if not hashes:
            return {}
        jobs: dict[str, dict[str, Any]] = {}
        try:
            if not self.sid:
                await self.login()
            for start in range(0, len(hashes), 50):
                batch = set(hashes[start:start + 50])
                for attempt in range(2):
                    response = await self.http.get(
                        self.base + "/api/v2/torrents/info", params={"hashes": "|".join(sorted(batch))},
                        headers=self.headers(), timeout=httpx.Timeout(15, connect=5), follow_redirects=False,
                    )
                    if response.status_code in {401, 403} and attempt == 0:
                        await self.login()
                        continue
                    if response.status_code in {401, 403}:
                        self.sid = ""
                        self.retry_after = time.monotonic() + 60
                    response.raise_for_status()
                    break
                rows = response.json()
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError("Invalid torrent list")
                for row in rows:
                    h = torrent_hash(row.get("hash"))
                    if h is not None and h in batch:
                        jobs[h] = row
            return jobs
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceError("qbittorrent", "qBittorrent is unavailable; check its address and connection", True) from exc
