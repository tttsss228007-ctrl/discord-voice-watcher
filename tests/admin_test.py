"""Офлайн-тесты админки в Telegram: доступ, меню, команды, кнопки, overrides."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from main import (
    AdminOverrides,
    AdminPanel,
    Config,
    TelegramBridge,
    Watcher,
    format_uptime,
    parse_command,
    read_log_tail,
)


class FakeApi:
    """Подменяет Telegram API: getUpdates по событию, остальное — в списки."""

    def __init__(self):
        self.batches = []
        self.sent = []
        self.edits = []
        self.answers = []
        self.deleted = []
        self.event = asyncio.Event()

    def push(self, batch):
        self.batches.append(batch)
        self.event.set()

    async def __call__(self, method, params, timeout=30):
        if method == "getUpdates":
            while not self.batches:
                self.event.clear()
                await self.event.wait()
            return {"ok": True, "result": self.batches.pop(0)}
        if method == "sendMessage":
            self.sent.append(
                (
                    str(params["chat_id"]),
                    params.get("text", ""),
                    params.get("reply_markup"),
                )
            )
            return {"ok": True, "result": {"message_id": 10}}
        if method == "editMessageText":
            self.edits.append(
                (
                    str(params["chat_id"]),
                    params["message_id"],
                    params.get("text", ""),
                    params.get("reply_markup"),
                )
            )
            return {"ok": True, "result": True}
        if method == "answerCallbackQuery":
            self.answers.append(
                (params.get("callback_query_id"), params.get("text", ""))
            )
            return {"ok": True}
        if method == "deleteMessage":
            self.deleted.append((str(params["chat_id"]), params["message_id"]))
            return {"ok": True}
        raise AssertionError(method)


def message(update_id, chat_id, text, username=None):
    chat = {"id": chat_id, "type": "private", "first_name": "U"}
    if username:
        chat["username"] = username
    return {"update_id": update_id, "message": {"chat": chat, "text": text}}


def callback(update_id, user_id, data, message_id=77, chat_id=None):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": user_id},
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id if chat_id is not None else user_id, "type": "private"},
            },
            "data": data,
        },
    }


async def settle():
    for _ in range(60):
        await asyncio.sleep(0.01)


def build(tmp, cfg):
    overrides = AdminOverrides(Path(tmp) / "admin.json")
    bridge = TelegramBridge("token", [], Path(tmp) / "telegram.json")
    panel = AdminPanel(
        cfg,
        bridge,
        overrides,
        log_path=Path(tmp) / "watcher.log",
        min_action_interval=0.0,
    )
    bridge.admin = panel
    return bridge, panel, overrides


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Config()
        cfg.telegram_admin_chat_ids = ["999"]
        cfg.ignore_user_ids = {111, 222}
        cfg.watch_role_ids = {5}
        cfg.shots_enabled = True

        bridge, panel, overrides = build(tmp, cfg)
        api = FakeApi()
        bridge._api = api
        task = asyncio.create_task(bridge._poll())

        # 1. чужой /admin: получает свой chat_id и НЕ подписывается
        api.push([message(1, 555, "/admin")])
        await settle()
        assert bridge.chat_ids == [], bridge.chat_ids
        assert api.sent and "555" in api.sent[-1][1], api.sent
        assert "только для владельца" in api.sent[-1][1], api.sent
        print("stranger-admin .. ok")

        # 2. чужое обычное сообщение по-прежнему подписывает
        api.push([message(2, 555, "привет")])
        await settle()
        assert bridge.chat_ids == ["555"], bridge.chat_ids
        print("autosubscribe ... ok")

        # 3. админ /admin: меню с кнопками и аптаймом
        api.push([message(3, 999, "/admin@MyBot")])
        await settle()
        chat, text, keyboard = api.sent[-1]
        assert chat == "999"
        assert "Админка voice-watcher" in text and "Аптайм" in text, text
        assert keyboard and any(
            button["callback_data"] == "admin:status"
            for row in keyboard["inline_keyboard"]
            for button in row
        ), keyboard
        print("admin-menu ...... ok")

        # 4. чужой callback: alert «Нет доступа», сообщение не меняется
        api.push([callback(4, 555, "admin:subs")])
        await settle()
        assert api.answers[-1][1] == "Нет доступа", api.answers
        assert not api.edits, api.edits
        print("stranger-button . ok")

        # 5. подписчики: экран и удаление
        api.push([callback(5, 999, "admin:subs")])
        await settle()
        assert api.edits, api.edits
        assert "555" in api.edits[-1][2], api.edits[-1]
        api.push([message(6, 999, "/subs del 555")])
        await settle()
        assert bridge.chat_ids == [], bridge.chat_ids
        print("subs-screen ..... ok")

        # 6. игнор: add / del / reset, файл сохраняется
        api.push([message(7, 999, "/ignore add 333")])
        await settle()
        assert 333 in overrides.ignore_add, overrides
        saved = json.loads((Path(tmp) / "admin.json").read_text(encoding="utf-8"))
        assert saved["ignore_add"] == [333], saved

        api.push([message(8, 999, "/ignore del 111")])
        await settle()
        assert 111 in overrides.ignore_remove, overrides
        assert 111 not in overrides.effective_ignore(cfg.ignore_user_ids)

        api.push([callback(9, 999, "admin:ignore")])
        await settle()
        assert "333" in api.edits[-1][2] and "111" in api.edits[-1][2], api.edits[-1]

        api.push([message(10, 999, "/ignore reset")])
        await settle()
        assert not overrides.ignore_add and not overrides.ignore_remove
        print("ignore-commands . ok")

        # 7. /test — только админу
        before = len(api.sent)
        api.push([message(11, 999, "/test")])
        await settle()
        assert len(api.sent) == before + 1
        assert api.sent[-1][0] == "999" and "Тест" in api.sent[-1][1], api.sent[-1]
        print("test-only-admin . ok")

        # 8. /logs и /logs N
        (Path(tmp) / "watcher.log").write_text(
            "\n".join(f"line {i}" for i in range(1, 21)) + "\n", encoding="utf-8"
        )
        api.push([message(12, 999, "/logs 5")])
        await settle()
        assert "line 16" in api.sent[-1][1] and "line 1\n" not in api.sent[-1][1], api.sent[-1]
        api.push([message(13, 999, "/logs abc")])
        await settle()
        assert "число" in api.sent[-1][1], api.sent[-1]
        print("logs-command .... ok")

        # 9. кнопки: статус, тест, закрыть
        panel.set_context(account="alt#0001", server="Тестовый сервер")
        api.push([callback(14, 999, "admin:status")])
        await settle()
        assert "alt#0001" in api.edits[-1][2] and "Тестовый сервер" in api.edits[-1][2]
        api.push([callback(15, 999, "admin:test")])
        await settle()
        assert api.sent[-1][0] == "999" and "Тест" in api.sent[-1][1]
        assert api.answers[-1][1] == "✅ отправлено"
        api.push([callback(16, 999, "admin:close")])
        await settle()
        assert api.deleted == [("999", 77)], api.deleted
        print("buttons ......... ok")

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        # 10. админка работает и при выключенной авто-подписке
        bridge2 = TelegramBridge(
            "token", [], Path(tmp) / "telegram2.json", auto_subscribe=False
        )
        panel2 = AdminPanel(
            cfg, bridge2, overrides,
            log_path=Path(tmp) / "watcher.log",
            min_action_interval=0.0,
        )
        bridge2.admin = panel2
        api2 = FakeApi()
        bridge2._api = api2
        task2 = asyncio.create_task(bridge2._poll())
        api2.push([message(20, 777, "привет")])
        await settle()
        assert bridge2.chat_ids == [], bridge2.chat_ids
        assert not api2.sent, api2.sent
        api2.push([message(21, 999, "/admin")])
        await settle()
        assert api2.sent and "Админка voice-watcher" in api2.sent[-1][1], api2.sent
        task2.cancel()
        try:
            await task2
        except asyncio.CancelledError:
            pass
        print("no-autosub-admin  ok")

        # 11. Watcher учитывает overrides
        watcher = Watcher(cfg, object(), object(), overrides=overrides)
        role = SimpleNamespace(id=5)
        member_ignored = SimpleNamespace(id=111, bot=False, roles=[role])
        member_other = SimpleNamespace(id=333, bot=False, roles=[role])
        assert watcher.is_watched(member_ignored) is False
        assert watcher.is_watched(member_other) is True

        overrides.remove_ignore(111, cfg.ignore_user_ids)
        overrides.add_ignore(333, cfg.ignore_user_ids)
        assert watcher.is_watched(member_ignored) is True
        assert watcher.is_watched(member_other) is False

        overrides.ignore_add.clear()
        overrides.ignore_remove.clear()
        overrides.save()
        reloaded = AdminOverrides(Path(tmp) / "admin.json")
        reloaded.load()
        assert reloaded.ignore_add == set() and reloaded.ignore_remove == set()
        print("watcher-override  ok")

    # 11. форматирование и парсер
    assert format_uptime(5) == "5 с"
    assert format_uptime(125) == "2 мин"
    assert format_uptime(2 * 3600 + 14 * 60) == "2 ч 14 мин"
    assert format_uptime(86400 + 3 * 3600) == "1 д 3 ч"
    assert parse_command("/ignore@bot add 123") == ("ignore", ["add", "123"])
    assert parse_command("просто текст") == ("", [])
    print("format-uptime ... ok")

    print("\nadmin ok")


asyncio.run(main())
