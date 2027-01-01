"""
Filename: domain.py
Author: Christian Blank
Created Date: 2026-09-11
Description: Shared models for service configuration, media identities and request options.
"""

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl, model_validator


class ServiceKind(StrEnum):
    """Supported Arr services and their persisted configuration keys."""
    RADARR = "radarr"
    SONARR = "sonarr"
    LIDARR = "lidarr"


class ServiceConfig(BaseModel):
    """Connection details and request defaults for one Arr service.

    Empty allowlists permit any profile or folder offered by that service.
    Credentials are stored with the configuration and must not be logged or
    included in validation messages shown to users.
    """
    kind: ServiceKind
    url: HttpUrl
    api_key: str = Field(min_length=1)
    enabled: bool = True
    username: str = ""
    password: str = ""
    quality_profile: int | None = None
    root_folder: str = ""
    metadata_profile: int | None = None
    allowed_profiles: list[int] = Field(default_factory=list)
    allowed_folders: list[str] = Field(default_factory=list)
    search: bool = True
    minimum_availability: Literal["announced", "inCinemas", "released"] = "released"
    season_folder: bool = True
    tags: list[str] = Field(default_factory=list)
    requester_tag: bool = False

    @model_validator(mode="after")
    def base_url_only(self) -> "ServiceConfig":
        """Reject query strings, fragments and credentials embedded in the service URL."""
        if self.url.query or self.url.fragment or self.url.username or self.url.password:
            raise ValueError("Use a base URL without query, fragment or embedded credentials")
        return self


GameService = Literal["questarr", "romarrng"]
GAME_SERVICES = ("questarr", "romarrng")


class MediaRef(BaseModel):
    """Catalog identity captured when a user selects a search result.

    external_id is a TMDB, TVDB or MusicBrainz identifier, not an Arr database
    row ID. Album requests also carry the MusicBrainz artist_id so submission
    can locate their parent artist in Lidarr.
    """
    service: ServiceKind | GameService
    external_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=500)
    kind: Literal["movie", "series", "artist", "album", "game", "rom"]
    artist_id: str | None = None
    # Leave existing media's persisted JSON unchanged.
    platform: str | None = Field(default=None, exclude_if=lambda value: value is None)
    platform_id: int | None = Field(default=None, gt=0, exclude_if=lambda value: value is None)
    platform_name: str | None = Field(default=None, max_length=100, exclude_if=lambda value: value is None)
    architecture: Literal["x64", "arm64", "x86", "universal"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def consistent(self) -> "MediaRef":
        """Reject mismatched service/media types and albums without an artist identity."""
        expected = {"movie": "radarr", "series": "sonarr", "artist": "lidarr", "album": "lidarr",
                    "game": "questarr", "rom": "romarrng"}
        if self.service != expected[self.kind]:
            raise ValueError("Media kind does not match service")
        if self.kind == "album" and not self.artist_id:
            raise ValueError("Album requests require an artist identity")
        if self.kind in ("game", "rom"):
            if (self.artist_id is not None or not re.fullmatch(r"[1-9][0-9]{0,14}", self.external_id)
                    or not self.platform or not re.fullmatch(r"[a-z0-9_-]{1,60}", self.platform)
                    or not self.platform_id or not self.platform_name or not self.platform_name.strip()):
                raise ValueError("A game requires a catalog identity and a platform")
            if self.kind == "game":
                expected_id = {"windows": 6, "linux": 3, "macos": 14}.get(self.platform)
                if self.platform_id != expected_id or self.architecture is None:
                    raise ValueError("Invalid PC platform or architecture")
            elif self.architecture is not None:
                raise ValueError("A ROM does not have a PC architecture")
        elif any(value is not None for value in (self.platform, self.platform_id,
                                                 self.platform_name, self.architecture)):
            raise ValueError("Game fields are not supported for this media")
        return self

    @property
    def display_title(self) -> str:
        """Show the selected platform without changing the catalog title sent to the provider."""
        if self.platform_name:
            return f"{self.title} · {self.platform_name}"
        return self.title


class Options(BaseModel):
    """Requested profiles, destination and monitoring scope, before service defaults are applied."""
    quality_profile: int | None = None
    root_folder: str = ""
    metadata_profile: int | None = None
    monitoring: Literal["selected", "all", "future", "none"] = "all"
    seasons: list[int] = Field(default_factory=list)


class SearchResult(BaseModel):
    """A selectable catalog item with the details needed for its preview and season choices."""
    ref: MediaRef
    overview: str = ""
    image: str = ""
    seasons: list[int] = Field(default_factory=list)
    in_library: bool = False


class ServiceError(Exception):
    """Service failure with a safe display message and an explicit retry decision.

    category identifies the failure for diagnostics. retryable allows the
    request worker to schedule another attempt; it does not replay the call.
    """
    def __init__(self, category: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.category = category
        self.retryable = retryable


Json = dict[str, Any]
