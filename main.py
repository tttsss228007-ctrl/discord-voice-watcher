#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Discord voice watcher (selfbot).

Следит за участниками с заданной ролью на одном сервере и пишет в ЛС,
когда они заходят в публичный войс или включают демку (Go Live).

Запуск:
    python main.py            # рабочий режим
    python main.py --check    # проверить токен / роль / каналы / ЛС
    python main.py --test     # прислать тестовые уведомления
"""

from __future__ import annotations

import argparse
import asyncio
import html as html_lib
import json
import logging
import logging.handlers
import os
import re
import sys
import time

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import aiohttp
import discord

BASE_DIR = Path(__file__).resolve().parent
log = logging.getLogger("watcher")

# ── цвета embed'ов ───────────────────────────────────────────────────────────
C_JOIN = 0x2ECC71      # зелёный
C_MOVE = 0x95A5A6      # серый
C_LEAVE = 0x7F8C8D     # тёмно-серый
C_COMBINED = 0xE67E22  # оранжевый
C_DEMO = 0xE74C3C      # красный
C_CAMERA = 0x3498DB    # синий
C_INFO = 0x5865F2      # discord-блюрпл

# Расширения, которые считаем картинками (если Discord не отдал content-type).
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


# ═════════════════════════════════════════════════════════════════════════════
#  Конфиг
# ═════════════════════════════════════════════════════════════════════════════

@dataclass
class Config:
    guild_id: int = 0
    watch_role_ids: set[int] = field(default_factory=set)
    watch_user_ids: set[int] = field(default_factory=set)
    ignore_user_ids: set[int] = field(default_factory=set)
    ignore_bots: bool = True

    only_public: bool = True
    ignore_channel_ids: set[int] = field(default_factory=set)
    merge_window_seconds: float = 4.0
    notify_join: bool = True
    notify_move: bool = True
    notify_leave: bool = False
    notify_stream_start: bool = True
    notify_stream_stop: bool = False
    notify_camera: bool = False
    notify_current_on_start: bool = True
    cooldown_seconds: float = 20.0
    move_cooldown_seconds: float = 8.0
    stream_cooldown_seconds: float = 10.0

    # скриншоты / картинки в Telegram
    shots_enabled: bool = True
    shots_channels: str = "voice_and_public"
    shots_require_voice: bool = True
    shots_watched_only: bool = True
    shots_max_images: int = 10
    shots_max_mb: float = 20.0
    shots_cooldown_seconds: float = 5.0
    shots_ignore_channel_ids: set[int] = field(default_factory=set)

    dm_user_ids: list[int] = field(default_factory=list)
    webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_ids: list[str] = field(default_factory=list)
    telegram_auto_subscribe: bool = True
    min_send_interval_seconds: float = 1.5

    log_level: str = "INFO"


def _ids(section: dict, key: str) -> set[int]:
    out: set[int] = set()
    for raw in section.get(key, []) or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            log.warning("не число в %s: %r — пропускаю", key, raw)
            continue
        if value:
            out.add(value)
    return out


def load_config(path: Path) -> Config:
    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    d = raw.get("discord", {})
    v = raw.get("voice", {})
    s = raw.get("screenshots", {})
    n = raw.get("notify", {})
    lg = raw.get("logging", {})

    # Секреты можно держать в env (панель хостинга), а не в config.toml.
    telegram_token = str(n.get("telegram_bot_token", "") or "").strip()
    telegram_token = telegram_token or os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()

    chat_ids = [str(x) for x in (n.get("telegram_chat_ids", []) or []) if str(x).strip()]
    if not chat_ids:
        raw_chats = os.environ.get("TELEGRAM_CHAT_IDS", "") or os.environ.get("TELEGRAM_CHAT_ID", "")
        chat_ids = [part for part in re.split(r"[,\s]+", raw_chats.strip()) if part]

    shots_channels = str(s.get("channels", "voice_and_public") or "").strip().lower()
    if shots_channels not in ("voice_only", "public_only", "voice_and_public"):
        log.warning(
            "screenshots.channels=%r не понимаю — беру voice_and_public", shots_channels
        )
        shots_channels = "voice_and_public"

    return Config(
        guild_id=int(d.get("guild_id", 0) or 0),
        watch_role_ids=_ids(d, "watch_role_ids"),
        watch_user_ids=_ids(d, "watch_user_ids"),
        ignore_user_ids=_ids(d, "ignore_user_ids"),
        ignore_bots=bool(d.get("ignore_bots", True)),
        only_public=bool(v.get("only_public", True)),
        ignore_channel_ids=_ids(v, "ignore_channels"),
        merge_window_seconds=float(v.get("merge_window_seconds", 4)),
        notify_join=bool(v.get("notify_join", True)),
        notify_move=bool(v.get("notify_move", True)),
        notify_leave=bool(v.get("notify_leave", False)),
        notify_stream_start=bool(v.get("notify_stream_start", True)),
        notify_stream_stop=bool(v.get("notify_stream_stop", False)),
        notify_camera=bool(v.get("notify_camera", False)),
        notify_current_on_start=bool(v.get("notify_current_on_start", True)),
        cooldown_seconds=float(v.get("cooldown_seconds", 20)),
        move_cooldown_seconds=float(v.get("move_cooldown_seconds", 8)),
        stream_cooldown_seconds=float(v.get("stream_cooldown_seconds", 10)),
        shots_enabled=bool(s.get("enabled", True)),
        shots_channels=shots_channels,
        shots_require_voice=bool(s.get("require_voice", True)),
        shots_watched_only=bool(s.get("watched_only", True)),
        shots_max_images=max(1, int(s.get("max_images", 10) or 10)),
        shots_max_mb=max(1.0, float(s.get("max_mb", 20) or 20)),
        shots_cooldown_seconds=max(0.0, float(s.get("cooldown_seconds", 5) or 0)),
        shots_ignore_channel_ids=_ids(s, "ignore_channel_ids"),
        dm_user_ids=[int(x) for x in (n.get("dm_user_ids", []) or []) if int(x)],
        webhook_url=str(n.get("webhook_url", "") or "").strip(),
        telegram_bot_token=telegram_token,
        telegram_chat_ids=chat_ids,
        telegram_auto_subscribe=bool(n.get("telegram_auto_subscribe", True)),
        min_send_interval_seconds=float(n.get("min_send_interval_seconds", 1.5)),
        log_level=str(lg.get("level", "INFO")).upper(),
    )


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("\"'")
        os.environ.setdefault(key.strip(), value)


def validate(cfg: Config, token: str) -> list[str]:
    problems: list[str] = []
    if cfg.guild_id <= 0:
        problems.append("discord.guild_id не задан")
    if not cfg.watch_role_ids and not cfg.watch_user_ids:
        problems.append("не заданы watch_role_ids/watch_user_ids — буду следить за всеми подряд")
    if not cfg.dm_user_ids and not cfg.webhook_url and not (cfg.telegram_bot_token and cfg.telegram_chat_ids):
        problems.append("некуда слать: заполни notify.dm_user_ids (или вебхук/телеграм)")
    if not token:
        problems.append("DISCORD_TOKEN пуст — открой .env и вставь токен alt-аккаунта")
    if cfg.merge_window_seconds < 0:
        problems.append("voice.merge_window_seconds не может быть отрицательным")
    if cfg.shots_enabled and not cfg.telegram_bot_token:
        problems.append(
            "screenshots.enabled=true, но TELEGRAM_BOT_TOKEN пуст — картинки будут теряться"
        )
    return problems


# ═════════════════════════════════════════════════════════════════════════════
#  Уведомления
# ═════════════════════════════════════════════════════════════════════════════

@dataclass
class Notification:
    title: str
    body: str
    color: int = C_INFO
    header: bool = False

    def content(self) -> str:
        head = f"## {self.title}" if self.header else self.title
        return f"{head}\n{self.body}"

    @property
    def plain(self) -> str:
        return f"{self.title}\n{self.body.replace('**', '')}"

    def telegram_html(self) -> str:
        """Текст для Telegram: **жирный** -> <b>, всё остальное экранируется."""

        def fmt(text: str) -> str:
            parts = text.split("**")
            out = []
            for index, part in enumerate(parts):
                escaped = html_lib.escape(part)
                out.append(f"<b>{escaped}</b>" if index % 2 else escaped)
            return "".join(out)

        head = f"<b>{html_lib.escape(self.title)}</b>"
        return f"{head}\n{fmt(self.body)}"[:4000]

    def webhook_payload(self) -> dict:
        return {
            "username": "Voice Watcher",
            "embeds": [{"title": self.title, "description": self.body, "color": self.color}],
            "allowed_mentions": {"parse": []},
        }


@dataclass
class MediaItem:
    """Одна картинка из сообщения Discord."""

    url: str
    filename: str = "image"
    size: int = 0
    content_type: str = ""
    proxy_url: str = ""

    @property
    def ext(self) -> str:
        name = self.filename.lower()
        return name[name.rfind(".") :] if "." in name else ""

    @property
    def is_photo(self) -> bool:
        """Форматы, которые Telegram принимает как обычное фото."""
        return self.ext in (".png", ".jpg", ".jpeg")


@dataclass
class MediaNotification:
    """Подпись + картинки, которые надо переслать в Telegram."""

    caption_html: str
    plain: str
    items: list[MediaItem]
    max_mb: float = 20.0


class TelegramBridge:
    """Рассылка в Telegram всем, кто написал боту.

    Подписки и offset getUpdates хранятся в JSON, чтобы переживать рестарт.
    Новый человек просто пишет боту /start — и попадает в рассылку.
    """

    def __init__(self, token: str, extra_chat_ids: list[str], state_path: Path) -> None:
        self.token = token
        self.state_path = state_path
        self._chats: dict[str, str] = {str(x): "" for x in extra_chat_ids}
        self._offset = 0
        self._task: Optional[asyncio.Task] = None
        self._session: Optional[aiohttp.ClientSession] = None

    # ── подписки ────────────────────────────────────────────────────────────
    @property
    def chat_ids(self) -> list[str]:
        return list(self._chats)

    def load(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:
            log.warning("telegram: не смог прочитать подписки — %s", exc)
            return
        for chat_id, name in (data.get("chats") or {}).items():
            self._chats[str(chat_id)] = str(name or "")
        self._offset = int(data.get("offset") or 0)

    def save(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            payload = {"chats": self._chats, "offset": self._offset}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.state_path)
        except Exception as exc:
            log.warning("telegram: не смог сохранить подписки — %s", exc)

    # ── жизненный цикл ──────────────────────────────────────────────────────
    async def start(self, poll: bool = True) -> None:
        self.load()
        if poll:
            self._task = asyncio.create_task(self._poll(), name="telegram")
        log.info("telegram: подписчиков — %s", len(self._chats))
        if not self._chats:
            log.warning("telegram: пока никто не подписан — пусть напишут боту /start")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.save()
        if self._session and not self._session.closed:
            await self._session.close()

    # ── HTTP ────────────────────────────────────────────────────────────────
    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _api(self, method: str, params: dict, timeout: float = 30) -> dict:
        session = await self._http()
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            async with session.post(
                url, json=params, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as response:
                return await response.json(content_type=None)
        except Exception as exc:
            return {"ok": False, "description": f"сеть: {exc}"}

    async def _api_form(self, method: str, form: aiohttp.FormData, timeout: float = 120) -> dict:
        session = await self._http()
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            async with session.post(
                url, data=form, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as response:
                return await response.json(content_type=None)
        except Exception as exc:
            return {"ok": False, "description": f"сеть: {exc}"}

    async def _say(self, chat_id: str, text: str) -> None:
        await self._api(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        )

    # ── опрос новых подписчиков ─────────────────────────────────────────────
    async def _poll(self) -> None:
        while True:
            params: dict[str, Any] = {"timeout": 25, "allowed_updates": ["message"]}
            if self._offset:
                params["offset"] = self._offset
            data = await self._api("getUpdates", params, timeout=40)

            if not data.get("ok"):
                description = str(data.get("description") or "неизвестная ошибка")
                code = data.get("error_code")
                log.error("telegram getUpdates: %s", description)
                if code == 409 or "webhook" in description.lower():
                    log.error(
                        "telegram: у бота включён вебхук — опрос новых подписчиков "
                        "остановлен (сними вебхук, если нужна авто-подписка)"
                    )
                    return
                await asyncio.sleep(10)
                continue

            advanced = False
            added = False
            for update in data.get("result") or []:
                update_id = int(update.get("update_id") or 0)
                if update_id >= self._offset:
                    self._offset = update_id + 1
                    advanced = True

                message = update.get("message") or update.get("edited_message") or {}
                chat = message.get("chat") or {}
                chat_id = chat.get("id")
                if not chat_id:
                    continue

                chat_id = str(chat_id)
                name = chat.get("username") or chat.get("title") or chat.get("first_name") or ""
                text = str(message.get("text") or "").strip().lower()

                if text.startswith("/stop"):
                    if self._chats.pop(chat_id, None) is not None:
                        added = True
                        log.info("telegram: отписка %s (%s)", chat_id, name or "?")
                    await self._say(chat_id, "🔕 Отписался. Вернуть уведомления — команда /start")
                    continue

                if chat_id not in self._chats:
                    self._chats[chat_id] = str(name)
                    added = True
                    log.info("telegram: новая подписка %s (%s)", chat_id, name or "?")
                    await self._say(
                        chat_id,
                        "✅ Готово! Буду присылать сюда уведомления о войсе.\n"
                        "Отключить — команда /stop",
                    )
                elif text.startswith("/start"):
                    await self._say(chat_id, "✅ Уведомления уже включены")

            if advanced or added:
                self.save()

    # ── отправка уведомления всем подписчикам ───────────────────────────────
    async def send(self, text: str) -> bool:
        if not self._chats:
            log.warning("telegram: подписчиков нет — пусть кто-нибудь напишет боту /start")
            return False

        ok = False
        dead: list[str] = []
        for chat_id in list(self._chats):
            data = await self._api(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if data.get("ok"):
                ok = True
                continue

            description = str(data.get("description") or "")
            log.error("telegram %s: %s", chat_id, description)
            lowered = description.lower()
            if (
                data.get("error_code") == 403
                or "blocked" in lowered
                or "chat not found" in lowered
                or "deactivated" in lowered
            ):
                dead.append(chat_id)

        if dead:
            for chat_id in dead:
                self._chats.pop(chat_id, None)
            self.save()
            log.info("telegram: убрал недоступных — %s", len(dead))
        return ok

    # ── пересылка картинок ──────────────────────────────────────────────────
    def _drop_dead_if_blocked(self, chat_id: str, data: dict) -> None:
        description = str(data.get("description") or "").lower()
        if (
            data.get("error_code") == 403
            or "blocked" in description
            or "chat not found" in description
            or "deactivated" in description
        ):
            if self._chats.pop(chat_id, None) is not None:
                self.save()
                log.info("telegram: убрал недоступного — %s", chat_id)

    async def send_photos(self, media: MediaNotification) -> bool:
        if not self._chats:
            log.warning("telegram: подписчиков нет — картинку пропускаю")
            return False
        if not media.items:
            return False

        ok = False
        for chat_id in list(self._chats):
            try:
                sent = await self._send_media_to(chat_id, media)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("telegram %s: картинка не ушла — %s", chat_id, exc)
                sent = False
            ok = ok or sent
        return ok

    async def _send_media_to(self, chat_id: str, media: MediaNotification) -> bool:
        items = media.items[:10]

        # Альбом: все картинки — обычные фото и помещаются в лимит sendPhoto.
        album_limit = 5 * 1024 * 1024
        if len(items) > 1 and all(
            item.is_photo and (not item.size or item.size <= album_limit) for item in items
        ):
            payload = []
            for index, item in enumerate(items):
                row: dict[str, Any] = {"type": "photo", "media": item.url}
                if index == 0 and media.caption_html:
                    row["caption"] = media.caption_html[:1024]
                    row["parse_mode"] = "HTML"
                payload.append(row)
            data = await self._api(
                "sendMediaGroup", {"chat_id": chat_id, "media": payload}, timeout=90
            )
            if data.get("ok"):
                return True
            self._drop_dead_if_blocked(chat_id, data)
            log.warning(
                "telegram %s: альбом не прошёл (%s) — шлю по одной",
                chat_id,
                data.get("description"),
            )

        sent_any = False
        links: list[str] = []
        for index, item in enumerate(items):
            caption = media.caption_html if index == 0 else ""
            if await self._send_media_item(chat_id, item, caption, media.max_mb):
                sent_any = True
            else:
                links.append(item.url)

        if links:
            prefix = "" if sent_any else f"{media.plain}\n"
            await self._say(chat_id, f"{prefix}Ссылка: {' '.join(links)}")
        return sent_any or bool(links)

    async def _send_media_item(
        self, chat_id: str, item: MediaItem, caption: str, max_mb: float
    ) -> bool:
        caption = caption[:1024]
        method = "sendPhoto" if item.is_photo else "sendDocument"
        field = "photo" if item.is_photo else "document"
        params: dict[str, Any] = {"chat_id": chat_id, field: item.url}
        if caption:
            params["caption"] = caption
            params["parse_mode"] = "HTML"

        data = await self._api(method, params, timeout=60)
        if data.get("ok"):
            return True
        self._drop_dead_if_blocked(chat_id, data)
        log.warning(
            "telegram %s: %s по URL не прошёл (%s) — качаю и заливаю",
            chat_id,
            method,
            data.get("description"),
        )

        max_bytes = int(max(1.0, max_mb) * 1024 * 1024)
        if item.size and item.size > max_bytes:
            log.warning(
                "telegram: %s весит %.1f МБ (лимит %s МБ) — пришлю ссылкой",
                item.filename,
                item.size / 1024 / 1024,
                max_mb,
            )
            return False

        content = await self._download(item.url, max_bytes)
        if content is None and item.proxy_url:
            content = await self._download(item.proxy_url, max_bytes)
        if content is None:
            return False

        form = aiohttp.FormData()
        form.add_field("chat_id", chat_id)
        if caption:
            form.add_field("caption", caption)
            form.add_field("parse_mode", "HTML")
        form.add_field(
            field,
            content,
            filename=item.filename or "image",
            content_type=item.content_type or "application/octet-stream",
        )
        data = await self._api_form(method, form, timeout=120)
        if data.get("ok"):
            return True
        self._drop_dead_if_blocked(chat_id, data)
        log.error("telegram %s: %s не удался — %s", chat_id, method, data.get("description"))
        return False

    async def _download(self, url: str, limit: int) -> Optional[bytes]:
        if not url:
            return None
        try:
            session = await self._http()
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=90)
            ) as response:
                if response.status >= 400:
                    log.warning(
                        "telegram: не смог скачать картинку — HTTP %s", response.status
                    )
                    return None
                data = await response.content.read(limit + 1)
                if len(data) > limit:
                    log.warning("telegram: картинка больше лимита — пропускаю")
                    return None
                return data
        except Exception as exc:
            log.warning("telegram: не смог скачать картинку — %s", exc)
            return None


class Notifier:
    """Очередь отправки: один воркер, пауза между сообщениями, дедуп канала ЛС."""

    def __init__(self, cfg: Config, client: discord.Client) -> None:
        self.cfg = cfg
        self.client = client
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._worker: Optional[asyncio.Task] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._dm_channels: dict[int, discord.abc.Messageable] = {}
        self._dm_lock = asyncio.Lock()
        self.telegram: Optional[TelegramBridge] = None

    # ── жизненный цикл ──────────────────────────────────────────────────────
    async def start(self) -> None:
        self._worker = asyncio.create_task(self._run(), name="notifier")

    async def stop(self) -> None:
        if self._worker is not None:
            await self.drain(timeout=40)
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
        if self._session and not self._session.closed:
            await self._session.close()

    async def drain(self, timeout: float = 60) -> None:
        """Дождаться, пока очередь уведомлений опустеет."""
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("очередь уведомлений не опустела за %s с", timeout)

    def send(self, notification: Notification) -> None:
        self._queue.put_nowait(notification)

    def send_media(self, media: MediaNotification) -> None:
        self._queue.put_nowait(media)

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if isinstance(item, MediaNotification):
                    await self._deliver_media(item)
                else:
                    await self._deliver(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("не удалось отправить уведомление")
            finally:
                self._queue.task_done()
            await asyncio.sleep(max(0.0, self.cfg.min_send_interval_seconds))

    async def _deliver_media(self, media: MediaNotification) -> None:
        if self.telegram is None or not self.telegram.chat_ids:
            log.warning("картинка: нет подписчиков Telegram — пропускаю")
            return
        if await self.telegram.send_photos(media):
            log.info("отправлено (telegram, фото): %s", media.plain.splitlines()[0])
        else:
            log.error("не доставлено (telegram, фото): %s", media.plain.splitlines()[0])

    async def _deliver(self, notification: Notification) -> None:
        targets: list[tuple[str, Any]] = []
        if self.cfg.dm_user_ids:
            targets.append(("ЛС", self._send_dm))
        if self.cfg.webhook_url:
            targets.append(("вебхук", self._send_webhook))
        if self.telegram is not None and self.telegram.chat_ids:
            targets.append(("telegram", self._send_telegram))

        if not targets:
            log.error("некуда слать: %s", notification.plain.splitlines()[0])
            return

        results = await asyncio.gather(
            *(sender(notification) for _, sender in targets), return_exceptions=True
        )
        title = notification.plain.splitlines()[0]
        for (label, _), result in zip(targets, results):
            if isinstance(result, Exception):
                log.error("%s: исключение — %s", label, result)
            elif result:
                log.info("отправлено (%s): %s", label, title)
            else:
                log.error("не доставлено (%s): %s", label, title)

    # ── Discord ЛС ──────────────────────────────────────────────────────────
    async def _dm_channel(self, user_id: int) -> discord.abc.Messageable:
        async with self._dm_lock:
            cached = self._dm_channels.get(user_id)
            if cached is not None:
                return cached
            user = self.client.get_user(user_id) or await self.client.fetch_user(user_id)
            channel = user.dm_channel or await user.create_dm()
            self._dm_channels[user_id] = channel
            return channel

    async def _send_dm(self, notification: Notification) -> bool:
        text = notification.content()
        ok = False
        for user_id in self.cfg.dm_user_ids:
            for attempt in (1, 2):
                try:
                    channel = await self._dm_channel(user_id)
                    await channel.send(text)
                    ok = True
                    break
                except discord.Forbidden:
                    log.error(
                        "ЛС %s закрыты. Подружись с этим аккаунтом "
                        "или включи «Принимать ЛС от участников серверов»",
                        user_id,
                    )
                    self._dm_channels.pop(user_id, None)
                    break
                except discord.NotFound:
                    self._dm_channels.pop(user_id, None)
                    if attempt == 2:
                        log.error("не удалось открыть ЛС с %s", user_id)
                except discord.HTTPException as exc:
                    if exc.status == 429 and attempt == 1:
                        await asyncio.sleep(float(getattr(exc, "retry_after", 2)) + 0.5)
                        continue
                    log.error("HTTP %s при отправке в ЛС %s: %s", exc.status, user_id, exc)
                    break
        return ok

    # ── вебхук / телеграм ───────────────────────────────────────────────────
    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def _post(self, label: str, url: str, payload: dict) -> bool:
        try:
            session = await self._http()
            async with session.post(url, json=payload) as response:
                if response.status >= 400:
                    text = (await response.text())[:300]
                    log.error("%s: HTTP %s — %s", label, response.status, text)
                    return False
                return True
        except Exception as exc:
            log.error("%s: сетевая ошибка — %s", label, exc)
            return False

    async def _send_webhook(self, notification: Notification) -> bool:
        return await self._post("webhook", self.cfg.webhook_url, notification.webhook_payload())

    async def _send_telegram(self, notification: Notification) -> bool:
        if self.telegram is None:
            return False
        return await self.telegram.send(notification.telegram_html())


# ═════════════════════════════════════════════════════════════════════════════
#  Вотчер
# ═════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Actor:
    id: int
    name: str


@dataclass
class VoiceSnapshot:
    channel_id: Optional[int] = None
    stream: bool = False
    video: bool = False


@dataclass
class PendingJoin:
    channel_id: int
    prev_channel_id: Optional[int]
    kind: str  # "join" | "move"
    task: asyncio.Task


class Watcher:
    def __init__(self, cfg: Config, notifier: Notifier, client: discord.Client) -> None:
        self.cfg = cfg
        self.notifier = notifier
        self.client = client
        self._states: dict[int, VoiceSnapshot] = {}
        self._pending: dict[int, PendingJoin] = {}
        self._last_sent: dict[tuple[int, str], float] = {}
        self._seen_messages: dict[int, float] = {}
        self._last_shot: dict[int, float] = {}
        self._guild: Optional[discord.Guild] = None

    # ── фильтры ─────────────────────────────────────────────────────────────
    def is_watched(self, member: discord.Member) -> bool:
        cfg = self.cfg
        if cfg.ignore_bots and member.bot:
            return False
        if member.id in cfg.ignore_user_ids:
            return False
        if member.id in cfg.watch_user_ids:
            return True
        if cfg.watch_role_ids:
            return any(role.id in cfg.watch_role_ids for role in member.roles)
        return not cfg.watch_user_ids

    def channel_allowed(self, channel: Optional[discord.abc.GuildChannel]) -> bool:
        if channel is None:
            return False
        if not isinstance(channel, discord.VoiceChannel):
            return False
        if channel.id in self.cfg.ignore_channel_ids:
            return False
        guild = channel.guild
        if guild.afk_channel is not None and channel.id == guild.afk_channel.id:
            return False
        if not self.cfg.only_public:
            return True
        perms = channel.permissions_for(guild.default_role)
        return bool(perms.view_channel and perms.connect)

    # ── картинки из чатов ───────────────────────────────────────────────────
    def shots_channel_allowed(self, channel: Optional[discord.abc.GuildChannel]) -> bool:
        cfg = self.cfg
        if channel is None or channel.id in cfg.shots_ignore_channel_ids:
            return False

        kind = getattr(channel, "type", None)
        is_voice = kind in (discord.ChannelType.voice, discord.ChannelType.stage_voice)
        is_text = kind in (discord.ChannelType.text, discord.ChannelType.news)

        if not is_voice and not is_text:
            return False
        if cfg.shots_channels == "voice_only" and not is_voice:
            return False
        if cfg.shots_channels == "public_only" and not is_text:
            return False
        if is_text:
            guild = channel.guild
            perms = channel.permissions_for(guild.default_role)
            if not perms.view_channel:
                return False
        return True

    @staticmethod
    def _is_image(attachment) -> bool:
        content_type = str(getattr(attachment, "content_type", "") or "").lower()
        if content_type.startswith("image/"):
            return True
        name = str(getattr(attachment, "filename", "") or "").lower()
        return name.endswith(IMAGE_EXTENSIONS)

    @staticmethod
    def _media_item(attachment) -> MediaItem:
        return MediaItem(
            url=str(getattr(attachment, "url", "") or ""),
            filename=str(getattr(attachment, "filename", "") or "image"),
            size=int(getattr(attachment, "size", 0) or 0),
            content_type=str(getattr(attachment, "content_type", "") or ""),
            proxy_url=str(getattr(attachment, "proxy_url", "") or ""),
        )

    async def on_message(self, message: discord.Message) -> None:
        cfg = self.cfg
        if not cfg.shots_enabled:
            return
        guild = message.guild
        if guild is None or guild.id != cfg.guild_id:
            return
        if not message.attachments:
            return

        now = time.monotonic()
        if message.id in self._seen_messages:
            return
        self._seen_messages[message.id] = now
        if len(self._seen_messages) > 2000:
            cutoff = now - 3600
            self._seen_messages = {
                key: seen for key, seen in self._seen_messages.items() if seen >= cutoff
            }

        channel = message.channel
        if not self.shots_channel_allowed(channel):
            return

        member = guild.get_member(message.author.id) or message.author
        if getattr(member, "bot", False):
            return
        if cfg.shots_watched_only and not self.is_watched(member):
            return
        if cfg.shots_require_voice:
            voice = getattr(member, "voice", None)
            if voice is None or voice.channel is None:
                return

        items = [
            self._media_item(attachment)
            for attachment in message.attachments
            if self._is_image(attachment)
        ]
        items = [item for item in items if item.url]
        if not items:
            return
        items = items[: cfg.shots_max_images]

        last = self._last_shot.get(channel.id)
        if last is not None and now - last < cfg.shots_cooldown_seconds:
            log.debug("кулдаун картинок: #%s", channel.name)
            return
        self._last_shot[channel.id] = now

        caption_html, plain = build_media_caption(member.display_name, channel.name, message)
        log.info("%s", plain.replace("\n", " | "))
        self.notifier.send_media(
            MediaNotification(caption_html, plain, items, cfg.shots_max_mb)
        )

    # ── состояние ───────────────────────────────────────────────────────────
    def seed(self, guild: discord.Guild) -> None:
        self._guild = guild
        self._states.clear()
        for channel in guild.voice_channels:
            for user_id, state in channel.voice_states.items():
                self._states[user_id] = VoiceSnapshot(
                    channel_id=channel.id,
                    stream=bool(state.self_stream),
                    video=bool(state.self_video),
                )
        log.info("снимок войса: %d участников в публичных/прочих каналах", len(self._states))

    # ── обработка события ───────────────────────────────────────────────────
    async def on_voice_state(self, member: discord.Member, before, after) -> None:
        if member.guild.id != self.cfg.guild_id:
            return

        snapshot = self._states.setdefault(member.id, VoiceSnapshot())
        prev_channel_id = snapshot.channel_id
        channel_id = after.channel.id if after.channel is not None else None

        stream_started = bool(after.self_stream) and not snapshot.stream
        stream_stopped = snapshot.stream and not after.self_stream
        camera_started = bool(after.self_video) and not snapshot.video
        camera_stopped = snapshot.video and not after.self_video

        snapshot.channel_id = channel_id
        snapshot.stream = bool(after.self_stream)
        snapshot.video = bool(after.self_video)

        if not self.is_watched(member):
            pending = self._pending.pop(member.id, None)
            if pending is not None:
                pending.task.cancel()
            return

        actor = Actor(member.id, member.display_name)

        # 1. Перемещение по каналам -------------------------------------------
        if prev_channel_id != channel_id:
            if channel_id is None:
                pending = self._pending.pop(member.id, None)
                if pending is not None:
                    pending.task.cancel()
                if self.cfg.notify_leave and self.channel_allowed(before.channel):
                    await self._emit(actor, "leave", before.channel.name, None)
            elif prev_channel_id is None:
                if self.channel_allowed(after.channel):
                    self._schedule(actor, "join", after.channel, None)
            else:
                pending = self._pending.pop(member.id, None)
                if pending is not None:
                    pending.task.cancel()
                if (
                    self.cfg.notify_move
                    and self.channel_allowed(after.channel)
                    and self.channel_allowed(before.channel)
                ):
                    self._schedule(actor, "move", after.channel, before.channel)

        # 2. Демка -------------------------------------------------------------
        if stream_started and after.channel is not None and self.channel_allowed(after.channel):
            pending = self._pending.pop(member.id, None)
            if pending is not None and pending.channel_id == after.channel.id:
                pending.task.cancel()
                await self._emit_combined(actor, after.channel, pending)
            elif self.cfg.notify_stream_start:
                await self._emit(actor, "demo", after.channel.name, None)

        if stream_stopped and self.cfg.notify_stream_stop and after.channel is not None:
            await self._emit(actor, "demo_stop", after.channel.name, None)

        # 3. Камера ------------------------------------------------------------
        if camera_started and self.cfg.notify_camera and after.channel is not None:
            await self._emit(actor, "camera", after.channel.name, None)
        if camera_stopped and self.cfg.notify_camera and after.channel is not None:
            await self._emit(actor, "camera_stop", after.channel.name, None)

    # ── мерж join+демка ─────────────────────────────────────────────────────
    def _schedule(
        self,
        actor: Actor,
        kind: str,
        channel: discord.VoiceChannel,
        prev_channel: Optional[discord.abc.GuildChannel],
    ) -> None:
        old = self._pending.pop(actor.id, None)
        if old is not None:
            old.task.cancel()

        delay = max(0.0, self.cfg.merge_window_seconds)
        prev_name = prev_channel.name if prev_channel is not None else None

        if delay == 0:
            asyncio.create_task(self._emit(actor, kind, channel.name, prev_name))
            return

        task = asyncio.create_task(
            self._flush_later(actor, kind, channel.id, channel.name, prev_name, delay)
        )
        self._pending[actor.id] = PendingJoin(
            channel_id=channel.id,
            prev_channel_id=prev_channel.id if prev_channel is not None else None,
            kind=kind,
            task=task,
        )

    async def _flush_later(
        self,
        actor: Actor,
        kind: str,
        channel_id: int,
        channel_name: str,
        prev_name: Optional[str],
        delay: float,
    ) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        pending = self._pending.get(actor.id)
        if pending is not None and pending.task is asyncio.current_task():
            self._pending.pop(actor.id, None)
        await self._emit(actor, kind, channel_name, prev_name)

    # ── отправка ────────────────────────────────────────────────────────────
    def _cooldown_ok(self, key: tuple[int, str]) -> bool:
        now = time.monotonic()
        if key[1] == "move":
            window = self.cfg.move_cooldown_seconds
        elif key[1] in ("demo", "demo_stop", "camera", "camera_stop"):
            window = self.cfg.stream_cooldown_seconds
        else:
            window = self.cfg.cooldown_seconds
        last = self._last_sent.get(key)
        if last is not None and now - last < window:
            log.debug("кулдаун: %s", key)
            return False
        self._last_sent[key] = now
        if len(self._last_sent) > 5000:
            cutoff = now - max(window, 60) * 10
            self._last_sent = {k: v for k, v in self._last_sent.items() if v >= cutoff}
        return True

    async def _emit(self, actor: Actor, kind: str, channel_name: str, prev_name: Optional[str]) -> None:
        if kind == "move":
            key = (actor.id, "move")
        elif kind in ("demo", "demo_stop", "camera", "camera_stop"):
            key = (actor.id, "stream")
        else:
            key = (actor.id, "voice")
        if not self._cooldown_ok(key):
            return
        notification = build_notification(kind, actor.name, channel_name, prev_name)
        if notification is not None:
            log.info("%s", notification.plain.replace("\n", " | "))
            self.notifier.send(notification)

    async def _emit_combined(self, actor: Actor, channel: discord.VoiceChannel, pending: PendingJoin) -> None:
        key = (actor.id, "stream")
        if not self._cooldown_ok(key):
            return
        if pending.kind == "join":
            body = f"**{actor.name}** зашёл в **#{channel.name}** и включил **демку**"
        else:
            prev_channel = (
                self._guild.get_channel(pending.prev_channel_id)
                if self._guild is not None and pending.prev_channel_id is not None
                else None
            )
            prev = f"**#{prev_channel.name}** → " if prev_channel is not None else ""
            body = f"**{actor.name}**: {prev}**#{channel.name}** и включил **демку**"
        notification = Notification("🖥️ ДЕМКА — зашёл и включил", body, C_COMBINED, header=True)
        log.info("%s", notification.plain.replace("\n", " | "))
        self.notifier.send(notification)

    # ── сводка при старте ───────────────────────────────────────────────────
    async def send_startup_summary(self, guild: discord.Guild) -> None:
        watched_rows: list[str] = []
        other_rows: list[str] = []

        for channel in guild.voice_channels:
            if not self.channel_allowed(channel):
                continue
            for user_id, state in channel.voice_states.items():
                member = guild.get_member(user_id)
                if member is None:
                    try:
                        member = await guild.fetch_member(user_id)
                    except Exception:
                        member = None
                watched = member is not None and self.is_watched(member)
                name = member.display_name if member is not None else str(user_id)
                marks = []
                if state.self_stream:
                    marks.append("🖥️ демка")
                if state.self_video:
                    marks.append("🎥 камера")
                suffix = f" • {' '.join(marks)}" if marks else ""
                row = f"<@{user_id}> (`{name}`) — **#{channel.name}**{suffix}"
                (watched_rows if watched else other_rows).append(row)

        if not watched_rows and not other_rows:
            self.notifier.send(
                Notification("🟢 Watcher запущен", "Публичные войсы сейчас пусты.", C_INFO, header=True)
            )
            return

        lines = [
            f"Сейчас в публичных войсах: **{len(watched_rows)}** под наблюдением, "
            f"**{len(other_rows)}** остальных."
        ]
        if watched_rows:
            lines.append("")
            lines.append("**🎯 С ролью (наблюдаю):**")
            lines.extend(watched_rows)
        if other_rows:
            lines.append("")
            lines.append("**👥 Без роли / в игноре:**")
            lines.extend(other_rows)

        chunks = chunk_lines(lines)
        for index, chunk in enumerate(chunks):
            title = "🟢 Watcher запущен" if index == 0 else "🟢 …продолжение"
            self.notifier.send(Notification(title, chunk, C_INFO, header=True))

    # ── тестовые сообщения ──────────────────────────────────────────────────
    async def send_samples(self) -> None:
        samples = [
            Notification("🔊 В войсе", "**Тестовый ник** зашёл в **#general**", C_JOIN),
            Notification("🔴 ДЕМКА", "**Тестовый ник** включил демку в **#general**", C_DEMO, header=True),
            Notification(
                "🖥️ ДЕМКА — зашёл и включил",
                "**Тестовый ник** зашёл в **#general** и включил **демку**",
                C_COMBINED,
                header=True,
            ),
            Notification("↔️ Перешёл", "**Тестовый ник**: **#afk** → **#general**", C_MOVE),
            Notification("✅ Проверка", "Если видишь это сообщение — связь работает.", C_INFO),
        ]
        for sample in samples:
            self.notifier.send(sample)


def build_notification(
    kind: str, name: str, channel: str, prev: Optional[str] = None
) -> Optional[Notification]:
    if kind == "join":
        return Notification("🔊 В войсе", f"**{name}** зашёл в **#{channel}**", C_JOIN)
    if kind == "move":
        return Notification("↔️ Перешёл", f"**{name}**: **#{prev}** → **#{channel}**", C_MOVE)
    if kind == "leave":
        return Notification("🚪 Вышел", f"**{name}** вышел из **#{channel}**", C_LEAVE)
    if kind == "demo":
        return Notification("🔴 ДЕМКА", f"**{name}** включил демку в **#{channel}**", C_DEMO, header=True)
    if kind == "demo_stop":
        return Notification("🖥️ Демка выключена", f"**{name}** выключил демку в **#{channel}**", C_MOVE)
    if kind == "camera":
        return Notification("🎥 Камера", f"**{name}** включил камеру в **#{channel}**", C_CAMERA)
    if kind == "camera_stop":
        return Notification("🎥 Камера выключена", f"**{name}** выключил камеру в **#{channel}**", C_MOVE)
    return None


def build_media_caption(name: str, channel: str, message: Any) -> tuple[str, str]:
    """Подпись для Telegram (HTML) и для лога (обычный текст)."""
    text = str(getattr(message, "content", "") or "").strip()
    if len(text) > 700:
        text = text[:700] + "…"
    jump_url = str(getattr(message, "jump_url", "") or "")

    plain_lines = ["📸 Картинка в чате", f"{name} — #{channel}"]
    if text:
        plain_lines.append(text)
    if jump_url:
        plain_lines.append(jump_url)
    plain = "\n".join(plain_lines)

    tg = (
        f"<b>📸 Картинка в чате</b>\n"
        f"<b>{html_lib.escape(name)}</b> — <b>#{html_lib.escape(channel)}</b>"
    )
    if text:
        tg += f"\n{html_lib.escape(text)}"
    if jump_url:
        tg += f"\n{html_lib.escape(jump_url)}"
    return tg[:1024], plain


def chunk_lines(lines: list[str], limit: int = 3500) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in lines:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


# ═════════════════════════════════════════════════════════════════════════════
#  Режимы
# ═════════════════════════════════════════════════════════════════════════════

async def run(cfg: Config, token: str, mode: str) -> None:
    client = discord.Client(chunk_guilds_at_startup=False)
    notifier = Notifier(cfg, client)
    watcher = Watcher(cfg, notifier, client)
    state = {"ready": False}

    telegram: Optional[TelegramBridge] = None
    if cfg.telegram_bot_token:
        telegram = TelegramBridge(
            cfg.telegram_bot_token,
            cfg.telegram_chat_ids,
            BASE_DIR / "data" / "telegram.json",
        )
        notifier.telegram = telegram

    @client.event
    async def on_ready() -> None:
        guild = client.get_guild(cfg.guild_id)
        log.info("вошёл как %s (%s)", client.user, client.user.id if client.user else "?")

        if guild is None:
            log.error(
                "аккаунт не состоит в сервере %s — проверь guild_id и что alt-аккаунт на сервере",
                cfg.guild_id,
            )
        else:
            log.info("сервер: %s (%s)", guild.name, guild.id)
            watcher.seed(guild)

        if mode == "check":
            await do_check(client, cfg, watcher, guild)
            await notifier.drain()
            await client.close()
            return

        if mode == "test":
            await watcher.send_samples()
            if guild is not None:
                await watcher.send_startup_summary(guild)
            await notifier.drain()
            await client.close()
            return

        if guild is not None and not state["ready"] and cfg.notify_current_on_start:
            await watcher.send_startup_summary(guild)

        state["ready"] = True
        log.info("слежу за сервером, жду событий…")

    @client.event
    async def on_voice_state_update(member, before, after) -> None:
        try:
            await watcher.on_voice_state(member, before, after)
        except Exception:
            log.exception("ошибка обработки voice state")

    @client.event
    async def on_message(message) -> None:
        try:
            await watcher.on_message(message)
        except Exception:
            log.exception("ошибка обработки сообщения")

    @client.event
    async def on_resumed() -> None:
        guild = client.get_guild(cfg.guild_id)
        if guild is not None:
            watcher.seed(guild)
            log.info("соединение восстановлено, снимок войса обновлён")

    @client.event
    async def on_disconnect() -> None:
        log.warning("отключился от gateway, пробую переподключиться…")

    if telegram is not None:
        await telegram.start(poll=cfg.telegram_auto_subscribe and mode == "run")
    await notifier.start()
    try:
        await client.start(token)
    finally:
        await notifier.stop()
        if telegram is not None:
            await telegram.stop()


def print_settings(cfg: Config) -> None:
    print()
    print("=== Настройки ===")
    print(f"  сервер:            {cfg.guild_id}")
    print(f"  роли:              {sorted(cfg.watch_role_ids) or '—'}")
    print(f"  пользователи:      {sorted(cfg.watch_user_ids) or '—'}")
    print(f"  окно мержа:        {cfg.merge_window_seconds:g} с")
    print(f"  только публичные:  {cfg.only_public}")
    shots = "вкл" if cfg.shots_enabled else "выкл"
    print(f"  картинки:          {shots} ({cfg.shots_channels}, макс. {cfg.shots_max_images})")
    print(f"  ЛС:                {cfg.dm_user_ids or '—'}")
    if cfg.telegram_bot_token:
        mode = "авто-подписка" if cfg.telegram_auto_subscribe else "только chat_ids"
        print(f"  telegram:          включён ({mode})")
    else:
        print("  telegram:          —")
    print()


async def do_check(
    client: discord.Client,
    cfg: Config,
    watcher: Watcher,
    guild: Optional[discord.Guild],
) -> None:
    print_settings(cfg)

    if guild is None:
        print("!! Аккаунт не на сервере — дальше проверять нечего.")
        return

    print(f"=== Сервер: {guild.name} ===")
    if guild.me is not None:
        perms = guild.me.guild_permissions
        print(f"  аккаунт: {guild.me}  (view_channel={perms.view_channel})")
    try:
        await asyncio.wait_for(guild.chunk(cache=True), timeout=20)
        print(f"  участников загружено: {len(guild.members)}")
    except Exception as exc:
        print(f"  ! не удалось догрузить участников: {exc}")

    print()
    print("=== Роли (id — имя) ===")
    for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
        mark = "  <-- наблюдаю" if role.id in cfg.watch_role_ids else ""
        print(f"  {role.id}  {role.name}{mark}")

    matched = [m for m in guild.members if watcher.is_watched(m)]
    print()
    print(f"=== Под фильтр попадает: {len(matched)} ===")
    for member in matched[:40]:
        print(f"  {member.id}  {member.display_name}")
    if len(matched) > 40:
        print(f"  … и ещё {len(matched) - 40}")

    print()
    print("=== Публичные войсы ===")
    found = False
    for channel in guild.voice_channels:
        allowed = watcher.channel_allowed(channel)
        if cfg.only_public and not allowed:
            continue
        found = True
        people = ", ".join(
            (guild.get_member(uid).display_name if guild.get_member(uid) else str(uid))
            for uid in channel.voice_states
        )
        print(f"  #{channel.name} ({channel.id}){' [игнор]' if channel.id in cfg.ignore_channel_ids else ''}")
        if people:
            print(f"      сейчас: {people}")
    if not found:
        print("  (нет публичных войсов)")

    print()
    print("=== ЛС ===")
    for user_id in cfg.dm_user_ids:
        try:
            user = await client.fetch_user(user_id)
            channel = user.dm_channel or await user.create_dm()
            print(f"  {user} ({user.id}) — ок, канал {channel.id}")
        except discord.Forbidden:
            print(f"  {user_id} — 403: подружись с аккаунтом или разреши ЛС с сервера")
        except Exception as exc:
            print(f"  {user_id} — ошибка: {exc}")

    if cfg.webhook_url:
        print("  вебхук: задан")

    print()
    print("=== Telegram ===")
    await check_telegram(cfg)


async def check_telegram(cfg: Config) -> None:
    if not cfg.telegram_bot_token:
        print("  не настроен")
        return

    base = f"https://api.telegram.org/bot{cfg.telegram_bot_token}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        try:
            async with session.get(f"{base}/getMe") as response:
                data = await response.json(content_type=None)
        except Exception as exc:
            print(f"  ошибка сети: {exc}")
            return

        if not data.get("ok"):
            print(f"  токен не принят: {data.get('description')}")
            return

        me = data.get("result") or {}
        print(f"  бот @{me.get('username')} — токен ок")

        if cfg.telegram_auto_subscribe:
            bridge = TelegramBridge(
                cfg.telegram_bot_token,
                cfg.telegram_chat_ids,
                BASE_DIR / "data" / "telegram.json",
            )
            bridge.load()
            print(f"  авто-подписка: включена, подписчиков в файле — {len(bridge.chat_ids)}")
            print("  новый получатель: открыть бота и нажать /start")
            if not bridge.chat_ids:
                print("  ! пока никто не подписан — уведомления в TG не уйдут")
            return

        if not cfg.telegram_chat_ids:
            print("  ! telegram_chat_ids не задан, а авто-подписка выключена")
            return

        for chat_id in cfg.telegram_chat_ids:
            try:
                async with session.get(f"{base}/getChat", params={"chat_id": chat_id}) as response:
                    info = await response.json(content_type=None)
            except Exception as exc:
                print(f"  чат {chat_id}: ошибка сети — {exc}")
                continue

            if info.get("ok"):
                chat = info.get("result") or {}
                title = chat.get("title") or chat.get("username") or chat.get("first_name") or chat_id
                print(f"  чат {chat_id}: ок ({chat.get('type')}) — {title}")
            else:
                print(
                    f"  чат {chat_id}: {info.get('description')} "
                    "(если «chat not found» — открой бота и нажми /start)"
                )


# ═════════════════════════════════════════════════════════════════════════════
#  Точка входа
# ═════════════════════════════════════════════════════════════════════════════

def setup_logging(level: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    formatter = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(getattr(logging, level, logging.INFO))
    console.setFormatter(formatter)
    root.addHandler(console)

    try:
        file_handler = logging.handlers.RotatingFileHandler(
            BASE_DIR / "watcher.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s"))
        root.addHandler(file_handler)
    except OSError as exc:
        log.warning("лог-файл недоступен (%s), пишу только в консоль", exc)

    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)


def main() -> int:
    parser = argparse.ArgumentParser(description="Discord voice watcher (selfbot)")
    parser.add_argument("--config", default=str(BASE_DIR / "config.toml"))
    parser.add_argument("--check", action="store_true", help="проверить токен, роль, каналы и ЛС")
    parser.add_argument("--test", action="store_true", help="прислать тестовые уведомления")
    parser.add_argument("--log-level", default=None)
    args = parser.parse_args()

    load_dotenv(BASE_DIR / ".env")

    try:
        cfg = load_config(Path(args.config))
    except FileNotFoundError:
        print(f"нет файла конфига: {args.config}")
        return 2
    except tomllib.TOMLDecodeError as exc:
        print(f"ошибка в config.toml: {exc}")
        return 2

    if args.log_level:
        cfg.log_level = args.log_level.upper()
    setup_logging(cfg.log_level)

    token = os.environ.get("DISCORD_TOKEN", "").strip()
    mode = "check" if args.check else "test" if args.test else "run"

    problems = validate(cfg, token)
    for problem in problems:
        (log.warning if mode != "run" else log.error)("проблема: %s", problem)

    if mode == "check" and not token:
        print_settings(cfg)
        print("Токена нет — проверил только конфиг. Заполни .env и повтори --check.")
        return 1 if problems else 0

    if mode == "run" and problems:
        log.error("исправь проблемы выше и запусти снова")
        return 2

    try:
        asyncio.run(run(cfg, token, mode))
    except KeyboardInterrupt:
        log.info("остановлено пользователем")
    except discord.LoginFailure:
        log.error("Discord не принял токен: проверь DISCORD_TOKEN в .env")
        return 3
    except discord.HTTPException as exc:
        log.error("Discord вернул ошибку: %s %s", exc.status, exc.text)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
