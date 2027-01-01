"""Contract, lifecycle and isolated web/Telegram checks using invented test titles."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from addarr.domain import MediaRef, Options, ServiceError
from addarr.engine import Engine
from addarr.games import GameConfig
from addarr.live_progress import card_text
from addarr.web import create_app
from test_telegram import bot, send
from test_web import post, setup


class FakeGames:
    def __init__(self, arr):
        self.arr = arr
        self.calls = []
        self.requests = {}
        self.timeout_after_accept = False
        self.offline = False
        self.version = 2
        self.response_override = None
        self.library = []
        self.results = [{
            "igdbId": 10, "title": "Example Game", "summary": "Fictional test game",
            "coverUrl": "https://images.igdb.com/igdb/image/upload/test.jpg",
            "platformOptions": [{"id": 6, "name": "PC (Microsoft Windows)"},
                                {"id": 3, "name": "Linux"},
                                {"id": 19, "name": "Super Nintendo Entertainment System"},
                                {"id": 8, "name": "PlayStation 2"},
                                {"id": 999, "name": "Unsupported"}],
        }]

    def handle(self, request):
        host = request.url.host
        if host not in ("questarr.test", "romarrng.test"):
            return self.arr.handle(request)
        path = request.url.path.removeprefix("/api/integration/seerrng/v1/")
        if request.headers["X-Api-Key"] != "GAME-SECRET":
            return httpx.Response(401)
        payload = json.loads(request.content) if request.content else None
        self.calls.append((host, request.method, path, payload))
        if self.offline:
            return httpx.Response(503, text="untrusted GAME-SECRET error")
        if self.response_override:
            return self.response_override
        if path == "ping":
            pc = host == "questarr.test"
            return httpx.Response(200, json={
                "apiVersion": 1, "requestContractVersion": self.version, "version": "test-version",
                "service": "Questarr" if pc else "ROMarrNG",
                "capabilities": {"catalog": True, "pcAcquisition": pc, "emulationAcquisition": not pc},
            })
        if path == "catalog/search":
            return httpx.Response(200, json=self.results)
        if path == "platforms":
            return httpx.Response(200, json=[
                {"slug": "snes", "name": "Super Nintendo", "aliases": ["Super Nintendo Entertainment System"]},
                {"slug": "ps2", "name": "PlayStation 2", "aliases": []},
            ])
        if path == "library/lookup":
            return httpx.Response(200, json={"matches": self.library, "ready": True, "partial": False})
        if path == "requests" and request.method == "POST":
            key = payload["externalRequestId"]
            if key not in self.requests:
                self.requests[key] = {"payload": payload, "externalRequestId": key,
                                      "status": "searching", "deliverable": False}
            else:
                assert payload == self.requests[key]["payload"]
            if self.timeout_after_accept:
                self.timeout_after_accept = False
                raise httpx.ReadTimeout("accepted remotely", request=request)
            return httpx.Response(202, json=self.requests[key])
        if path.startswith("requests/") and request.method == "GET":
            row = self.requests.get(path.split("/")[-1])
            return httpx.Response(200, json=row) if row else httpx.Response(404)
        raise AssertionError(f"Unexpected game provider path: {path}")


def configure(store, kind, **overrides):
    store.set_setting(f"game_service:{kind}", GameConfig.model_validate({
        "kind": kind, "url": f"http://{kind}.test", "api_key": "GAME-SECRET", "enabled": True,
        **overrides,
    }).model_dump(mode="json"))


@pytest.fixture
async def games(store, fake):
    remote = FakeGames(fake)
    async with httpx.AsyncClient(transport=httpx.MockTransport(remote.handle)) as http:
        yield Engine(store, http), remote


@pytest.mark.parametrize("kind,media_kind,platforms", [
    ("questarr", "game", ["windows", "linux"]), ("romarrng", "rom", ["snes", "ps2"]),
])
async def test_catalog_only_supported_variants_and_idempotent_request(games, store, kind, media_kind, platforms):
    engine, remote = games
    configure(store, kind)
    results = await engine.search(2, kind, "Example", media_kind)
    assert [r.ref.platform for r in results] == platforms
    assert all(r.ref.kind == media_kind for r in results)
    first, second = [await engine.create(2, r.ref, Options()) for r in results]
    assert first != second
    assert await engine.create(2, results[0].ref, Options()) == first
    assert not remote.requests
    remote.timeout_after_accept = True
    await engine.tick()
    assert store.one("SELECT state FROM requests WHERE id=?", (first,))["state"] == "queued"
    # Prove a new worker reconciles the accepted request with the exact same opaque ID.
    store.execute("UPDATE requests SET next_attempt=0 WHERE id=?", (first,))
    engine = Engine(store, engine.http)
    await engine.tick()
    row = store.one("SELECT * FROM requests WHERE id=?", (first,))
    assert row["state"] == "submitted"
    assert row["progress"] == "game_searching"
    assert len(remote.requests) == 1
    request = next(iter(remote.requests.values()))
    body = request["payload"]
    if kind == "questarr":
        assert body["variant"] == {"operatingSystem": "windows", "architecture": "x64"}
        assert body["igdbId"] == 10
    else:
        assert body["identity"] == {"catalogProvider": "igdb", "catalogId": 10, "platformId": 19}
        assert body["platform"] == "snes"
    request.update(status="downloading", percent=42.5)
    store.execute("UPDATE requests SET next_attempt=0 WHERE id=?", (first,))
    await engine.poll_progress()
    row = store.one("SELECT * FROM requests WHERE id=?", (first,))
    assert "42.5%" in card_text(engine, row, "es-es")
    request.update(status="available", deliverable=False)
    store.execute("UPDATE requests SET next_attempt=0 WHERE id=?", (first,))
    await engine.poll_progress()
    assert store.one("SELECT state FROM requests WHERE id=?", (first,))["state"] == "submitted"
    request.update(deliverable=True)
    store.execute("UPDATE requests SET next_attempt=0 WHERE id=?", (first,))
    await engine.poll_progress()
    assert store.one("SELECT state FROM requests WHERE id=?", (first,))["state"] == "available"
    await engine.tick()
    assert len(remote.requests) == 2


async def test_disabled_unauthorized_and_outage_do_not_break_existing_services(games, store, fake):
    engine, remote = games
    with pytest.raises(ServiceError, match="not configured"):
        await engine.search(2, "romarrng", "test")
    assert not remote.calls
    configure(store, "romarrng")
    with pytest.raises(PermissionError):
        await engine.search(55, "romarrng", "test")
    assert not remote.calls
    remote.offline = True
    await engine.check_health()
    assert engine.health["radarr"]["ok"]
    assert not engine.health["romarrng"]["ok"]
    assert "GAME-SECRET" not in str(engine.health)
    result = (await engine.search(2, "radarr", "Example", "movie"))[0]
    rid = await engine.create(2, result.ref, Options())
    await engine.tick()
    assert store.one("SELECT state FROM requests WHERE id=?", (rid,))["state"] == "submitted"
    assert len(fake.items["movie"]) == 1


async def test_key_change_revocation_and_provider_errors_fail_closed(games, store):
    engine, remote = games
    configure(store, "questarr")
    result = (await engine.search(2, "questarr", "Example"))[0]
    rid = await engine.create(2, result.ref, Options())
    configure(store, "questarr", api_key="ROTATED")
    await engine.tick()
    assert "address changed" in store.one("SELECT error FROM requests WHERE id=?", (rid,))["error"]
    assert not remote.requests
    configure(store, "questarr")
    rid = await engine.create(1, result.ref, Options())
    assert store.one("SELECT state FROM requests WHERE id=?", (rid,))["state"] == "pending"
    engine.action(rid, "approve", "admin", user_id=2)
    store.execute("UPDATE users SET status='revoked' WHERE id=1")
    await engine.tick()
    assert store.one("SELECT state FROM requests WHERE id=?", (rid,))["state"] == "failed"
    assert not remote.requests


async def test_remote_failure_no_blind_retry_and_shared_request(games, store):
    engine, remote = games
    configure(store, "questarr")
    ref = (await engine.search(2, "questarr", "Example"))[0].ref
    a = await engine.create(2, ref, Options())
    await engine.tick()
    b = await engine.create(1, ref, Options())
    engine.action(b, "approve", "admin", user_id=2)
    await engine.tick()
    assert store.one("SELECT remote_id FROM requests WHERE id=?", (b,))["remote_id"] == a
    assert len(remote.requests) == 1
    record = next(iter(remote.requests.values()))
    record["status"] = "failed"
    store.execute("UPDATE requests SET next_attempt=0")
    await engine.poll_progress()
    assert store.one("SELECT state FROM requests WHERE id=?", (b,))["state"] == "failed"
    engine.action(b, "retry", "admin", user_id=2)
    await engine.tick()
    assert len(remote.requests) == 1
    assert store.one("SELECT state FROM requests WHERE id=?", (b,))["state"] == "failed"
    assert not any(c[2].endswith("/retry") for c in remote.calls)


async def test_rom_existing_library_and_ambiguous_platform(games, store):
    engine, remote = games
    configure(store, "romarrng")
    result = (await engine.search(2, "romarrng", "Example"))[0]
    remote.library = [{"title": result.ref.title, "platform": result.ref.platform}]
    with pytest.raises(ServiceError, match="already"):
        await engine.create(2, result.ref, Options())
    assert not store.all("SELECT id FROM requests")
    remote.results[0]["coverUrl"] = "https://images.igdb.com.evil.test/secret"
    result = (await engine.search(2, "romarrng", "Example"))[0]
    assert not result.image
    with pytest.raises(ServiceError):
        await engine.create(2, result.ref, Options(root_folder="/unexpected"))


@pytest.mark.parametrize("value", [
    {"service": "radarr", "external_id": "10", "kind": "game", "title": "test"},
    {"service": "questarr", "external_id": "10", "kind": "game", "title": "test"},
    {"service": "romarrng", "external_id": "10", "kind": "rom", "title": "test",
     "platform": "../escape", "platform_id": 1, "platform_name": "test"},
    {"service": "questarr", "external_id": "10", "kind": "game", "title": "test",
     "platform": "linux", "platform_id": 6, "platform_name": "test", "architecture": "x64"},
])
def test_bad_identity_rejected(value):
    with pytest.raises(ValueError):
        MediaRef.model_validate(value)


async def test_contract_version_redirect_and_malformed_response(games, store):
    engine, remote = games
    configure(store, "questarr")
    remote.version = 999
    with pytest.raises(ServiceError, match="Compatible"):
        await engine.search(2, "questarr", "Example")
    for response in (
        httpx.Response(302, headers={"Location": "http://evil.test"}),
        httpx.Response(200, content=b"not JSON"),
        httpx.Response(200, content=b"x" * 1_048_577),
    ):
        remote.response_override = response
        with pytest.raises(ServiceError):
            await engine.search(2, "questarr", "Example")
    assert all(c[2] == "ping" for c in remote.calls)


async def test_telegram_optional_menu_confirm_and_permission(games, store):
    engine, remote = games
    async with bot(engine) as (app, ui, transport):
        await send(app, "/start")
        assert "Video games" not in str(transport.sent[-1])
        configure(store, "questarr")
        configure(store, "romarrng")
        await send(app, "/start")
        assert "Video games" in str(transport.sent[-1])
        await send(app, data="games")
        assert "new:game" in str(transport.sent[-1]) and "new:rom" in str(transport.sent[-1])
        await send(app, data="new:rom")
        await send(app, "Example")
        screen = next(iter(ui.screens.values()))
        nonce = screen["nonce"]
        await send(app, data=f"s:{nonce}:pick:0")
        assert not remote.requests
        await send(app, data=f"s:{nonce}:confirm")
        row = store.one("SELECT * FROM requests")
        assert json.loads(row["media"])["platform"] == "snes"
        assert row["state"] == "queued"
        await engine.tick()
        assert len(remote.requests) == 1
        await send(app, data=f"s:{nonce}:confirm")
        assert len(store.all("SELECT id FROM requests")) == 1


def test_web_game_settings_no_secrets_in_html_and_csrf(tmp_path, fake):
    remote = FakeGames(fake)
    app = create_app(tmp_path / "web", background=False, transport=httpx.MockTransport(remote.handle))
    with TestClient(app) as client:
        assert client.get("/games").url.path == "/login"
        setup(client, app)
        assert client.post("/games/questarr", data={"action": "save"}).status_code == 403
        assert not app.state.store.setting("game_service:questarr")
        result = post(client, "/games/questarr", action="test", url="http://questarr.test",
                      api_key="GAME-SECRET", enabled="on")
        assert result.status_code == 200 and "GAME-SECRET" not in result.text
        assert not app.state.store.setting("game_service:questarr")
        result = post(client, "/games/questarr", action="save", url="http://questarr.test/", enabled="on")
        assert result.status_code == 200 and "GAME-SECRET" not in result.text
        assert app.state.store.setting("game_service:questarr")["enabled"] is True
        assert "GAME-SECRET" not in client.get("/games").text
        assert post(client, "/games/questarr", action="save", url="http://other.test/", enabled="on").status_code == 400
        remote.offline = True
        assert post(client, "/games/questarr", action="save").status_code == 200
        assert not app.state.store.setting("game_service:questarr")["enabled"]
        assert client.get("/health/ready").status_code == 200


def test_legacy_media_serialization_unchanged():
    ref = MediaRef(service="radarr", kind="movie", external_id="123", title="Example")
    assert ref.model_dump() == {"service": "radarr", "kind": "movie", "external_id": "123",
                                "title": "Example", "artist_id": None}
