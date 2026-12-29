"""Isolated Web API and state normalization tests; no real service required."""
import unittest

import httpx

from addarr.domain import ServiceError
from addarr.qbittorrent import QbittorrentClient, QbittorrentConfig, metrics, torrent_hash

HASH = "a" * 40


class QbittorrentTests(unittest.IsolatedAsyncioTestCase):
    def config(self, **changes):
        return QbittorrentConfig(**({"url": "http://qb.test:8080", "username": "test",
                                    "password": "private", "mappings": {"radarr": 7}} | changes))

    async def test_login_and_scoped_read_reuse_session(self):
        calls = []

        def handle(request):
            calls.append(request)
            assert request.headers["origin"] == "http://qb.test:8080"
            if request.url.path.endswith("/login"):
                assert request.method == "POST"
                return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; HttpOnly; Path=/"})
            assert request.method == "GET"
            assert request.headers["cookie"] == "SID=abc"
            assert request.url.params["hashes"] == HASH
            return httpx.Response(200, json=[{"hash": HASH.upper(), "state": "downloading"},
                                             {"hash": "b" * 40, "state": "uploading"}])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            qb = QbittorrentClient(self.config(), http)
            self.assertEqual(list(await qb.jobs({HASH.upper(), "wrong"})), [HASH])
            self.assertEqual(list(await qb.jobs({HASH})), [HASH])
        self.assertEqual(len(calls), 3)

    async def test_modern_login_and_port_qualified_cookie(self):
        calls = []

        def handle(request):
            calls.append(request)
            if request.url.path.endswith("/login"):
                assert request.headers["cookie"] == ""
                return httpx.Response(204, headers={"Set-Cookie": "QBT_SID_8080=modern; Path=/; HttpOnly"})
            assert request.headers["cookie"] == "QBT_SID_8080=modern"
            if request.url.path.endswith("/version"):
                return httpx.Response(200, text="v5.2.0")
            assert request.url.params["hashes"] == HASH
            return httpx.Response(200, json=[{"hash": HASH, "state": "downloading"}])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            qb = QbittorrentClient(self.config(), http)
            await qb.probe()
            self.assertEqual(list(await qb.jobs({HASH})), [HASH])
        self.assertEqual(len(calls), 3)

    async def test_server_configured_cookie_name_and_reauthentication(self):
        logins = 0

        def handle(request):
            nonlocal logins
            if request.url.path.endswith("/login"):
                logins += 1
                name = "CUSTOM_SESSION" if logins == 1 else "QBT_SID_8080"
                assert request.headers["cookie"] == ""
                return httpx.Response(204, headers={"Set-Cookie": f"{name}=token{logins}; Path=/"})
            if logins == 1:
                assert request.headers["cookie"] == "CUSTOM_SESSION=token1"
                return httpx.Response(403)
            assert request.headers["cookie"] == "QBT_SID_8080=token2"
            return httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            self.assertEqual(await QbittorrentClient(self.config(), http).jobs({HASH}), {})
        self.assertEqual(logins, 2)

    async def test_success_without_unambiguous_session_is_rejected(self):
        cases = [
            (204, "", []),
            (200, "Fails.", [("Set-Cookie", "SID=abc; Path=/")]),
            (401, "", [("Set-Cookie", "QBT_SID_8080=abc; Path=/")]),
            (204, "", [("Set-Cookie", "SID=abc; Path=/"), ("Set-Cookie", "OTHER=def; Path=/")]),
            (200, "Ok.", [("Set-Cookie", "SID=; Path=/")]),
        ]
        for status, body, headers in cases:
            with self.subTest(status=status, body=body, count=len(headers)):
                def handle(request, status=status, body=body, headers=headers):
                    assert request.url.path.endswith("/login")
                    return httpx.Response(status, text=body, headers=headers)

                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                    with self.assertRaises(ServiceError):
                        await QbittorrentClient(self.config(), http).probe()

    async def test_session_expiration_reauthenticates_once(self):
        logins = 0

        def handle(request):
            nonlocal logins
            if request.url.path.endswith("/login"):
                logins += 1
                return httpx.Response(200, text="Ok.", headers={"Set-Cookie": f"SID={logins}; Path=/"})
            return httpx.Response(403) if logins == 1 else httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            self.assertEqual(await QbittorrentClient(self.config(), http).jobs({HASH}), {})
        self.assertEqual(logins, 2)

    async def test_bad_password_throttled_and_not_exposed(self):
        calls = 0

        def handle(request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, text="Fails.")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            qb = QbittorrentClient(self.config(), http)
            for _ in range(2):
                with self.assertRaises(ServiceError) as caught:
                    await qb.jobs({HASH})
                self.assertNotIn("private", str(caught.exception))
        self.assertEqual(calls, 1)

    async def test_repeated_forbidden_stops_login_retries(self):
        logins = 0

        def handle(request):
            nonlocal logins
            if request.url.path.endswith("/login"):
                logins += 1
                return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; Path=/"})
            return httpx.Response(403)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            qb = QbittorrentClient(self.config(), http)
            for _ in range(2):
                with self.assertRaises(ServiceError):
                    await qb.jobs({HASH})
        self.assertEqual(logins, 2)

    async def test_invalid_hash_does_not_make_requests(self):
        def handle(request):
            self.fail("Unexpected remote request")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            self.assertEqual(await QbittorrentClient(self.config(), http).jobs({"title"}), {})

    async def test_redirect_is_not_followed(self):
        calls = []

        def handle(request):
            calls.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://other.test/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as http:
            with self.assertRaises(ServiceError):
                await QbittorrentClient(self.config(), http).jobs({HASH})
        self.assertEqual(calls, ["qb.test"])

    async def test_probe_does_not_list_torrents(self):
        paths = []

        def handle(request):
            paths.append(request.url.path)
            if request.url.path.endswith("/login"):
                return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; Path=/"})
            return httpx.Response(200, text="v5.1.0")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            await QbittorrentClient(self.config(), http).probe()
        self.assertEqual(paths, ["/api/v2/auth/login", "/api/v2/app/version"])

    def test_metrics_and_completion_are_distinct(self):
        for state, expected in [("stoppedDL", "download_paused"), ("pausedDL", "download_paused"),
                                ("checkingUP", "download_checking"), ("stalledDL", "download_stalled"),
                                ("uploading", "waiting_import"), ("missingFiles", "download_failed"),
                                ("unknown", "download_unknown")]:
            self.assertEqual(metrics({"state": state})[0], expected)
        self.assertEqual(metrics({"state": "downloading", "progress": .25, "amount_left": 2000000,
                                  "eta": 61}), ("downloading", 25, 2, "0:01:01"))
        self.assertEqual(metrics({"state": "downloading", "progress": float("nan"), "eta": 8640000}),
                         ("downloading", None, None, ""))
        self.assertEqual(torrent_hash(HASH.upper()), HASH)
        self.assertIsNone(torrent_hash("invalid"))
        self.assertNotEqual(self.config().instance, self.config(mappings={"radarr": 8}).instance)


class TrackerTests(unittest.IsolatedAsyncioTestCase):
    async def test_dual_provider_scoped_progress_and_outage(self):
        import tempfile
        import time
        from pathlib import Path

        from addarr.domain import MediaRef, Options, ServiceConfig
        from addarr.downloads import DownloadTracker, download_text, request_downloads
        from addarr.engine import Engine
        from addarr.store import Store

        calls = []
        outage = False
        state = "downloading"

        def handle(request):
            calls.append(request)
            if request.url.host == "qb.test":
                if request.url.path.endswith("/login"):
                    return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; Path=/"})
                if outage:
                    return httpx.Response(503)
                assert request.url.params["hashes"] == HASH
                return httpx.Response(200, json=[{"hash": HASH, "state": state, "progress": .42,
                                                  "size": 3_000_000_000, "amount_left": 1_740_000_000,
                                                  "dlspeed": 2_400_000, "eta": 725}])
            if request.url.host == "sab.test":
                mode = request.url.params["mode"]
                return httpx.Response(200, json={mode: {"slots": [
                    {"nzo_id": "sab-job", "status": "Downloading", "percentage": "15"}
                ] if mode == "queue" else []}})
            path = request.url.path.rsplit("/", 1)[-1]
            if path == "downloadclient":
                return httpx.Response(200, json=[
                    {"id": 7, "name": "qBittorrent", "implementation": "QBittorrent"},
                    {"id": 8, "name": "SAB", "implementation": "Sabnzbd"},
                ])
            if path == "queue":
                rows = [{"movieId": 1, "downloadId": HASH.upper(), "downloadClient": "qBittorrent"},
                        {"movieId": 1, "downloadId": "sab-job", "downloadClient": "SAB"},
                        {"movieId": 99, "downloadId": "b" * 40, "downloadClient": "qBittorrent"}]
                return httpx.Response(200, json={"records": rows, "totalRecords": len(rows)})
            if path == "history":
                return httpx.Response(200, json={"records": [], "totalRecords": 0})
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "config")
            try:
                config = ServiceConfig(kind="radarr", url="http://radarr.test", api_key="test")
                store.set_setting("service:radarr", config.model_dump(mode="json"))
                store.set_setting("sabnzbd", {"url": "http://sab.test", "api_key": "test", "enabled": True})
                store.set_setting("qbittorrent", {"url": "http://qb.test:8080", "username": "u",
                                                  "password": "p", "enabled": True, "mappings": {"radarr": 7}})
                store.execute("INSERT INTO users(id,name,status,chat_id) VALUES(1,'Member','active',1)")
                async with (
                    httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http,
                    httpx.AsyncClient(transport=httpx.MockTransport(handle)) as qb_http,
                ):
                    engine = Engine(store, http)
                    tracker = DownloadTracker(engine, qb_http)
                    ref = MediaRef(service="radarr", kind="movie", external_id="123", title="Example")
                    rid = store.execute(
                        "INSERT INTO requests(user_id,media,options,identity,scope,state,created,updated,remote_id) "
                        "VALUES(1,?,?,?,'scope','submitted',?,?,1)",
                        (ref.model_dump_json(), Options().model_dump_json(), engine.client(ref.service).identity(ref),
                         time.time(), time.time()),
                    ).lastrowid

                    def row():
                        return store.one("SELECT * FROM requests WHERE id=?", (rid,))

                    await tracker.tick()
                    self.assertIn("42%", download_text(store, row()))
                    self.assertIn("15%", download_text(store, row()))
                    self.assertEqual(len(request_downloads(store, row())), 2)
                    job = next(d for d in request_downloads(store, row()) if d["nzo_id"] == HASH)
                    self.assertEqual((job["total_mb"], job["remaining"], job["speed_mb"]), (3000, 1740, 2.4))
                    state = "uploading"
                    await tracker.tick()
                    job = next(d for d in request_downloads(store, row()) if d["nzo_id"] == HASH)
                    self.assertIsNone(job["speed_mb"])
                    self.assertEqual(row()["state"], "submitted")
                    self.assertEqual({d["phase"] for d in request_downloads(store, row())},
                                     {"waiting_import", "downloading"})
                    outage = True
                    store.execute("UPDATE downloads SET seen=0 WHERE nzo_id=?", (HASH,))
                    await tracker.tick()
                    self.assertEqual({d["phase"] for d in request_downloads(store, row())},
                                     {"download_unknown", "downloading"})
                    job = next(d for d in request_downloads(store, row()) if d["nzo_id"] == HASH)
                    self.assertIsNone(job["total_mb"])
                    self.assertIsNone(job["speed_mb"])
                    qb_config = store.setting("qbittorrent")
                    qb_config["mappings"] = {}
                    store.set_setting("qbittorrent", qb_config)
                    await tracker.tick()
                    self.assertEqual(len(request_downloads(store, row())), 1)
                    self.assertEqual(row()["state"], "submitted")
                    self.assertTrue(all(r.method == "GET" or r.url.path.endswith("/login") for r in calls))
            finally:
                store.close()
