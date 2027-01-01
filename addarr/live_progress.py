"""Persistent, read-only Telegram request cards; never replace the poster."""

import json
import time
from typing import Any

from telegram import Bot, InlineKeyboardMarkup, Message
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from .downloads import request_downloads
from .domain import GAME_SERVICES, MediaRef, ServiceError
from .engine import Engine
from .i18n import game_progress_text, translate

EDIT_INTERVAL = 15
# Keep terminal and failure notifications as separate messages. All other
# recipients (including admins outside the origin) retain their normal outbox.
CARD_EVENTS = frozenset({
    "pending", "queued", "submitted", "progress", "downloading", "download_stalled",
    "download_queued", "download_paused", "download_checking", "download_extracting", "waiting_import",
})
ICONS = {
    "available": "✅", "failed": "❌", "rejected": "❌", "cancelled": "❌",
    "downloading": "🔵", "download_stalled": "⚠️", "download_failed": "❌",
    "download_unknown": "⚠️", "download_paused": "⏸", "download_checking": "🔎",
    "download_extracting": "📦", "waiting_import": "📦", "submitted": "🔎",
}


def quantity(mb: float, locale: str) -> str:
    """Format decimal MB/GB, matching the provider's byte conversion."""
    value = f"{mb / 1000:.2f} GB" if mb >= 1000 else f"{mb:.1f} MB"
    return value.replace(".", ",") if locale not in ("en-us",) else value


def card_text(engine: Engine, row: dict[str, Any], locale: str) -> str:
    """Show at most three distinct jobs, never invent a combined percentage."""
    def t(key: str, **values: object) -> str:
        return translate(locale, key, **values)

    media = json.loads(row["media"])
    is_game = media.get("service") in GAME_SERVICES
    title = (media["title"] + (" · " + media["platform_name"] if is_game else ""))[:180]
    state = row["state"]
    jobs: list[dict[str, Any]] = []
    if state == "submitted":
        ref = MediaRef.model_validate_json(row["media"])
        try:
            if row["identity"] == engine.client(ref.service).identity(ref):
                jobs = request_downloads(engine.store, row)
        except ServiceError:
            pass
    lines = [f"#{row['id']} · {title}"]
    if not jobs:
        lines.append(f"{ICONS.get(state, '🕒')} {t(state)}")
        if state in {"submitted", "available"} and row["progress"]:
            progress = str(row["progress"])
            if is_game:
                progress = game_progress_text(progress, locale)
                if state == "submitted" and row["error"]:
                    progress = t("download_unknown")
            lines.append(progress[:80])
    else:
        for index, job in enumerate(jobs[:3], 1):
            phase = job["phase"]
            prefix = f"{index}/{len(jobs)} · " if len(jobs) > 1 else ""
            lines.append(f"\n{prefix}{ICONS.get(phase, '🕒')} {t(phase)}")
            pct = job["percent"]
            if pct is not None and 0 <= pct <= 100:
                filled = min(20, int(pct / 5))
                percent = f"{pct:.1f}"
                if locale != "en-us":
                    percent = percent.replace(".", ",")
                lines.append(f"{'█' * filled}{'░' * (20 - filled)} {percent} %")
            total, remaining = job["total_mb"], job["remaining"]
            if total is not None and remaining is not None and 0 <= remaining <= total:
                lines.append(f"📦 {t('live_downloaded')} · {quantity(total - remaining, locale)} / {quantity(total, locale)}")
            elif remaining is not None:
                lines.append(f"📦 {quantity(remaining, locale)} {t('remaining')}")
            if job["speed_mb"] is not None:
                speed = f"{job['speed_mb']:.2f}"
                if locale != "en-us":
                    speed = speed.replace(".", ",")
                lines.append(f"⚡ {t('live_speed')} · {speed} MB/s")
            if job["eta"] and phase == "downloading":
                lines.append(f"⏳ {t('live_eta')} · {job['eta']}")
        if len(jobs) > 3:
            lines.append(t("live_more", count=len(jobs) - 3))
    # Telegram's caption limit is 1024 characters; bound UTF-16 as well as
    # Python characters so long supplementary-plane titles cannot overflow.
    return "\n".join(lines).encode("utf-16-le")[:2000].decode("utf-16-le", errors="ignore")


class LiveProgress:
    """Edit only a bot-owned confirmation in the request's original chat/topic."""

    def __init__(self, engine: Engine):
        self.engine, self.store = engine, engine.store
        self.retry_at = 0.0

    def protected(self, bot_id: int, chat_id: int, message_id: int) -> bool:
        return bool(self.store.one(
            "SELECT request_id FROM telegram_cards WHERE bot_id=? AND chat_id=? AND message_id=?",
            (bot_id, chat_id, message_id),
        ))

    def authorized(self, row: dict[str, Any], chat_id: int, thread_id: int | None) -> bool:
        """A card never grants access (including after a restart or policy change)."""
        if row["deleted"]:
            return False
        if row["chat_id"] is None:
            if chat_id != row["user_id"] or thread_id is not None:
                return False
        elif chat_id != row["chat_id"] or thread_id != row["thread_id"]:
            return False
        try:
            self.engine.authorize(row["user_id"], chat_id=row["chat_id"])
        except PermissionError:
            return False
        return True

    async def confirm(self, bot: Bot, message: Message, request_id: int, locale: str) -> None:
        """Freeze the confirmation screen, preserving its photo when editable."""
        row = self.store.one("SELECT * FROM requests WHERE id=?", (request_id,))
        if not row:
            return
        chat_id, thread = message.chat_id, message.message_thread_id
        if not self.authorized(row, chat_id, thread):
            return
        observed_at = time.time()
        text = card_text(self.engine, row, locale)
        photo = bool(message.photo)
        message_id = message.message_id
        existing = self.store.one("SELECT * FROM telegram_cards WHERE request_id=?", (request_id,))
        if existing and existing["bot_id"] == bot.id:
            # Do not silently detach an earlier card when a request is reused.
            # Remove the second confirmation's navigation but keep the first live.
            await self.edit(bot, chat_id, message_id, photo, text)
            return
        try:
            await self.edit(bot, chat_id, message_id, photo, text)
        except RetryAfter as exc:
            self.defer(exc)
            raise
        except TelegramError:
            # A preview may have disappeared. Keep the existing confirmation
            # fallback, and track its actual ID instead of the failed edit.
            sent = await message.reply_text(text, reply_markup=InlineKeyboardMarkup([]))
            message_id, photo = sent.message_id, False
        current = self.store.one("SELECT * FROM requests WHERE id=?", (request_id,))
        if current and self.authorized(current, chat_id, thread):
            self.store.execute(
                "INSERT INTO telegram_cards "
                "(request_id,bot_id,chat_id,thread_id,message_id,photo,last_text,last_state,observed_at,next_edit) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO UPDATE SET "
                "bot_id=excluded.bot_id,chat_id=excluded.chat_id,thread_id=excluded.thread_id,"
                "message_id=excluded.message_id,photo=excluded.photo,last_text=excluded.last_text,"
                "last_state=excluded.last_state,observed_at=excluded.observed_at,next_edit=excluded.next_edit,failures=0",
                (request_id, bot.id, chat_id, thread, message_id, int(photo), text, row["state"],
                 observed_at, time.time() + EDIT_INTERVAL),
            )

    def defer(self, exc: RetryAfter) -> int:
        """Share Telegram's server-directed backoff with the outbox."""
        value = exc.retry_after
        delay = max(EDIT_INTERVAL, int(value.total_seconds() if hasattr(value, "total_seconds") else value))
        self.retry_at = max(self.retry_at, time.time() + delay)
        return delay

    @staticmethod
    async def edit(bot: Bot, chat_id: int, message_id: int, photo: bool, text: str) -> None:
        markup = InlineKeyboardMarkup([])
        if photo:
            await bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=text, reply_markup=markup)
        else:
            await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, reply_markup=markup)

    def covering_card(
        self, bot_id: int, request_id: int, chat_id: int, thread: int | None, state: str,
    ) -> dict[str, Any] | None:
        """Find the healthy origin card eligible to represent this outbox event."""
        if state not in CARD_EVENTS:
            return None
        card = self.store.one(
            "SELECT * FROM telegram_cards WHERE request_id=? AND bot_id=? AND chat_id=? "
            "AND thread_id IS ? AND failures=0", (request_id, bot_id, chat_id, thread),
        )
        row = self.store.one("SELECT * FROM requests WHERE id=?", (request_id,))
        return card if card and row and self.authorized(row, chat_id, thread) else None

    async def refresh(self, bot: Bot) -> None:
        """Bound each batch, persist retry delays and avoid identical edits."""
        if time.time() < self.retry_at:
            return
        cards = self.store.all(
            "SELECT c.* FROM telegram_cards c JOIN requests r ON r.id=c.request_id "
            "WHERE c.bot_id=? AND c.next_edit<=? AND "
            "(r.deleted=1 OR r.state NOT IN ('available','rejected','cancelled','failed') OR r.state<>c.last_state) "
            "ORDER BY c.next_edit LIMIT 5", (bot.id, time.time()),
        )
        for card in cards:
            rid = card["request_id"]
            row = self.store.one("SELECT * FROM requests WHERE id=?", (rid,))
            if not row or not self.authorized(row, card["chat_id"], card["thread_id"]):
                self.store.execute("DELETE FROM telegram_cards WHERE request_id=?", (rid,))
                continue
            user = self.store.user(row["user_id"])
            assert user is not None
            now = time.time()
            text = card_text(self.engine, row, user["locale"])
            try:
                if text != card["last_text"]:
                    await self.edit(bot, card["chat_id"], card["message_id"], bool(card["photo"]), text)
            except BadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    self.store.execute("DELETE FROM telegram_cards WHERE request_id=?", (rid,))
                    continue
            except Forbidden:
                self.store.execute("DELETE FROM telegram_cards WHERE request_id=?", (rid,))
                continue
            except TelegramError as exc:
                failures = card["failures"] + 1
                delay = min(300, EDIT_INTERVAL * 2 ** (failures - 1))
                if isinstance(exc, RetryAfter):
                    delay = self.defer(exc)
                if failures >= 5 and not isinstance(exc, RetryAfter):
                    self.store.execute("DELETE FROM telegram_cards WHERE request_id=?", (rid,))
                else:
                    self.store.execute(
                        "UPDATE telegram_cards SET failures=?,next_edit=? WHERE request_id=?",
                        (failures, now + delay, rid),
                    )
                if isinstance(exc, RetryAfter):
                    return
                continue
            self.store.execute(
                "UPDATE telegram_cards SET last_text=?,last_state=?,observed_at=?,next_edit=?,failures=0 WHERE request_id=?",
                (text, row["state"], now, time.time() + EDIT_INTERVAL, rid),
            )
