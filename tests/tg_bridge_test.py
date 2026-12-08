import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from main import TelegramBridge


class FakeApi:
    """Подменяет Telegram API: батчи getUpdates по событию + лог sendMessage."""

    def __init__(self):
        self.batches = []
        self.sent = []
        self.blocked = set()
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
            chat = str(params["chat_id"])
            if chat in self.blocked:
                return {
                    "ok": False,
                    "error_code": 403,
                    "description": "Forbidden: bot was blocked by the user",
                }
            self.sent.append((chat, params.get("text", "")))
            return {"ok": True}
        raise AssertionError(method)


def message(update_id, chat_id, text, username=None):
    chat = {"id": chat_id, "type": "private", "first_name": "U"}
    if username:
        chat["username"] = username
    return {"update_id": update_id, "message": {"chat": chat, "text": text}}


async def settle():
    for _ in range(50):
        await asyncio.sleep(0.01)


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "telegram.json"
        bridge = TelegramBridge("token", [], state)
        api = FakeApi()
        bridge._api = api
        task = asyncio.create_task(bridge._poll())

        # 1. подписка
        api.push([message(1, 111, "/start", "vasya")])
        await settle()
        assert bridge.chat_ids == ["111"], bridge.chat_ids
        assert api.sent and "Готово" in api.sent[0][1], api.sent
        saved = json.loads(state.read_text(encoding="utf-8"))
        assert list(saved["chats"]) == ["111"], saved
        assert saved["offset"] == 2, saved
        print("subscribe ...... ok")

        # 2. повторный /start — не дублируется
        sent_before = len(api.sent)
        api.push([message(2, 111, "/start")])
        await settle()
        assert bridge.chat_ids == ["111"], bridge.chat_ids
        assert len(api.sent) == sent_before + 1, api.sent
        print("no-duplicate ... ok")

        # 3. /stop от незнакомца — просто ответ, без подписки
        api.push([message(3, 222, "/stop")])
        await settle()
        assert "222" not in bridge.chat_ids, bridge.chat_ids
        print("stop-unknown ... ok")

        # 4. отписка подписчика
        api.push([message(4, 111, "/stop")])
        await settle()
        assert bridge.chat_ids == [], bridge.chat_ids
        print("unsubscribe .... ok")

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        # 5. рассылка всем + вычистка заблокировавших
        bridge._chats = {"111": "vasya", "333": "petya"}
        api.blocked.add("333")
        api.sent.clear()
        ok = await bridge.send("<b>test</b>")
        assert ok is True, ok
        assert [c for c, _ in api.sent] == ["111"], api.sent
        assert "333" not in bridge.chat_ids, bridge.chat_ids
        print("broadcast ...... ok (403 -> отписан)")

        # 6. нет подписчиков
        bridge._chats = {}
        assert await bridge.send("x") is False
        print("no-recipients .. ok")

    print("\ntelegram ok")


asyncio.run(main())
