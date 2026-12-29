"""Live cards exercise the actual dispatcher, Telegram transport and SQLite."""

import time

import pytest
from telegram.error import BadRequest, Forbidden, RetryAfter

from addarr.domain import Options
from addarr.live_progress import LiveProgress, card_text
from addarr.qbittorrent import QbittorrentConfig
from addarr.store import Store
from test_engine import ref
from test_telegram import bot, send


async def confirm(app, ui, store, *, group=None, thread=None, photo=True):
    uid = 2
    chat = group or uid
    scope = dict(uid=uid, chat_id=chat, chat_type="supergroup" if group else "private", thread_id=thread)
    await send(app, "/movie Example", **scope)
    nonce = ui.screens[(chat, uid, thread)]["nonce"]
    prefix = f"g:{uid}:" if group else ""
    await send(app, data=f"{prefix}s:{nonce}:pick:0", **scope)
    await send(app, data=f"{prefix}s:{nonce}:confirm", photo=photo, message_id=42, **scope)
    return store.one("SELECT * FROM requests")["id"]


def seed_download(store, rid):
    cfg = {"url": "http://qb.test:8080", "username": "u", "password": "p",
           "enabled": True, "mappings": {"radarr": 7}}
    store.set_setting("qbittorrent", cfg)
    instance = QbittorrentConfig.model_validate(cfg).instance
    store.execute("UPDATE requests SET state='submitted' WHERE id=?", (rid,))
    job = store.execute(
        "INSERT INTO downloads(instance,nzo_id,phase,percent,remaining,total_mb,speed_mb,eta,seen) "
        "VALUES(?,?,'downloading',68.4,948,3000,2.4,'0:12:00',?)",
        (instance, "a" * 40, time.time()),
    ).lastrowid
    store.execute("INSERT INTO request_downloads VALUES(?,?)", (rid, job))
    return job


def due(store):
    store.execute("UPDATE telegram_cards SET next_edit=0")


@pytest.mark.parametrize("photo,endpoint", [(True, "editMessageCaption"), (False, "editMessageText")])
async def test_live_card_reuses_confirmation_and_keeps_final_notification(engine, store, photo, endpoint):
    store.execute("UPDATE users SET locale='es-es' WHERE id=2")
    async with bot(engine) as (app, ui, transport):
        rid = await confirm(app, ui, store, photo=photo)
        card = store.one("SELECT * FROM telegram_cards")
        assert card["message_id"] == 42 and bool(card["photo"]) == photo
        assert transport.sent[-1][0] == endpoint
        job = seed_download(store, rid)
        engine.event(rid, "downloads", "downloading")
        due(store)
        before = len(transport.sent)
        await ui.deliver()
        actions = transport.sent[before:]
        edits = [data for method, data in actions if method == endpoint]
        assert len(edits) == 1 and edits[0]["message_id"] == 42
        text = edits[0].get("caption", edits[0].get("text"))
        assert "68,4 %" in text and "2,05 GB / 3,00 GB" in text
        assert "2,40 MB/s" in text and "0:12:00" in text and "█" in text
        assert not any(method == "sendMessage" and int(data["chat_id"]) == 2 for method, data in actions)
        assert not any(method in ("sendPhoto", "editMessageMedia") for method, _ in actions)
        store.execute("UPDATE downloads SET percent=70 WHERE id=?", (job,))
        before = len(transport.sent)
        await ui.deliver()
        assert len(transport.sent) == before  # minimum interval
        due(store)
        await ui.deliver()
        assert "70,0 %" in transport.sent[-1][1].get("caption", transport.sent[-1][1].get("text"))
        due(store)
        before = len(transport.sent)
        await ui.deliver()
        assert len(transport.sent) == before  # unchanged text
        store.execute("UPDATE downloads SET phase='waiting_import',percent=100 WHERE id=?", (job,))
        due(store)
        await ui.deliver()
        assert "Esperando importación" in transport.sent[-1][1].get("caption", transport.sent[-1][1].get("text"))
        assert store.one("SELECT state FROM requests")["state"] == "submitted"
        store.execute("UPDATE requests SET state='available' WHERE id=?", (rid,))
        engine.event(rid, "worker", "available")
        due(store)
        before = len(transport.sent)
        await ui.deliver()
        actions = transport.sent[before:]
        assert any(method == endpoint and "✅" in data.get("caption", data.get("text", "")) for method, data in actions)
        assert any(method == "sendMessage" and int(data["chat_id"]) == 2 for method, data in actions)


async def test_card_survives_restart_and_hides_stale_metrics(engine, store):
    async with bot(engine) as (app, ui, _):
        rid = await confirm(app, ui, store)
        job = seed_download(store, rid)
    # A new store connection, engine and bot process use the stored reference.
    reopened = Store(store.directory)
    from addarr.engine import Engine
    try:
        restarted = Engine(reopened, engine.http)
        reopened.execute("UPDATE downloads SET seen=0 WHERE id=?", (job,))
        due(reopened)
        async with bot(restarted) as (app, ui, transport):
            await ui.deliver()
            edits = [data for method, data in transport.sent if method == "editMessageCaption"]
            assert len(edits) == 1 and edits[0]["message_id"] == 42
            assert "unavailable" in edits[0]["caption"]
            assert "68.4" not in edits[0]["caption"] and "MB/s" not in edits[0]["caption"]
    finally:
        reopened.close()


@pytest.mark.parametrize("revoke", ["user", "group", "delete"])
async def test_access_changes_stop_edits(engine, store, revoke):
    group = -100123456
    store.set_setting("allowed_group_ids", [group])
    async with bot(engine) as (app, ui, transport):
        rid = await confirm(app, ui, store, group=group, thread=12)
        seed_download(store, rid)
        if revoke == "user":
            store.execute("UPDATE users SET status='revoked' WHERE id=2")
        elif revoke == "group":
            store.set_setting("allowed_group_ids", [])
        else:
            await engine.manage_request(rid, "delete", "admin")
        due(store)
        before = len(transport.sent)
        await ui.deliver()
        assert not any(method.startswith("editMessage") for method, _ in transport.sent[before:])
        assert not store.one("SELECT * FROM telegram_cards")


@pytest.mark.parametrize("error", [BadRequest("Message to edit not found"), Forbidden("Forbidden")])
async def test_invalid_card_falls_back_to_notifications(engine, store, monkeypatch, error):
    async with bot(engine) as (app, ui, transport):
        rid = await confirm(app, ui, store)
        seed_download(store, rid)
        engine.event(rid, "downloads", "downloading")
        due(store)

        async def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(ui.live, "edit", fail)
        await ui.deliver()
        assert not store.one("SELECT * FROM telegram_cards")
        assert any(method == "sendMessage" and int(data["chat_id"]) == 2 and "Downloading" in data["text"]
                   for method, data in transport.sent)


async def test_retry_after_defers_card_and_outbox(engine, store, monkeypatch):
    async with bot(engine) as (app, ui, transport):
        rid = await confirm(app, ui, store)
        seed_download(store, rid)
        due(store)

        async def throttle(*args, **kwargs):
            raise RetryAfter(45)

        monkeypatch.setattr(ui.live, "edit", throttle)
        before = len(transport.sent)
        await ui.deliver()
        card = store.one("SELECT * FROM telegram_cards")
        assert card["failures"] == 1 and card["next_edit"] >= time.time() + 40
        assert ui.live.retry_at >= time.time() + 40
        await ui.deliver()
        assert len(transport.sent) == before


async def test_multiple_jobs_and_changed_service(engine, store):
    rid = await engine.create(2, ref(), Options())
    job = seed_download(store, rid)
    row = store.one("SELECT * FROM requests")
    store.execute(
        "INSERT INTO downloads(instance,nzo_id,phase,percent,seen) "
        "SELECT instance,'other','download_paused',20,seen FROM downloads WHERE id=?", (job,),
    )
    store.execute("INSERT INTO request_downloads SELECT ?,id FROM downloads WHERE nzo_id='other'", (rid,))
    text = card_text(engine, row, "en-us")
    assert "1/2" in text and "2/2" in text and "20.0 %" in text
    assert "Download paused" in text
    assert not LiveProgress(engine).covering_card(999, rid, 2, None, "downloading")
    row["identity"] = "old-arr-instance"
    assert "68.4" not in card_text(engine, row, "en-us")


async def test_pending_phase_event_waits_for_confirmed_card_or_fallback(engine, store, monkeypatch):
    async with bot(engine) as (app, ui, transport):
        rid = await confirm(app, ui, store)
        seed_download(store, rid)
        engine.event(rid, "downloads", "downloading")
        await ui.deliver()
        event = store.one(
            "SELECT o.* FROM outbox o JOIN events e ON o.event_id=e.id "
            "WHERE e.action='downloading' AND o.chat_id=2"
        )
        assert event["state"] == "pending" and event["next_attempt"] > time.time()
        due(store)
        store.execute("UPDATE outbox SET next_attempt=0 WHERE id=?", (event["id"],))

        async def missing(*args, **kwargs):
            raise BadRequest("Message to edit not found")

        monkeypatch.setattr(ui.live, "edit", missing)
        await ui.deliver()
        assert store.one("SELECT state FROM outbox WHERE id=?", (event["id"],))["state"] == "sent"
        assert any(method == "sendMessage" and int(data["chat_id"]) == 2 and "Downloading" in data["text"]
                   for method, data in transport.sent)
