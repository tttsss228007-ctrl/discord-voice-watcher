# Smoke-тест пересылки картинок: фильтры канала, роли, войса и вложений.

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import discord

from main import Config, MediaNotification, Watcher

ROLE_ID = 7


class FakePermissions:
    def __init__(self, view_channel: bool):
        self.view_channel = view_channel
        self.connect = True


class FakeGuild:
    def __init__(self, public: bool = True, member=None):
        self.id = 1
        self.default_role = object()
        self.afk_channel = None
        self._public = public
        self._member = member

    def get_member(self, user_id):
        return self._member


class FakeChannel:
    def __init__(self, guild, kind=discord.ChannelType.text, public=True, cid=10, name="чат"):
        self.guild = guild
        self.type = kind
        self.id = cid
        self.name = name
        self._public = public

    def permissions_for(self, role):
        return FakePermissions(self._public)


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id


class FakeMember:
    def __init__(self, uid=100, roles=(ROLE_ID,), bot=False, voice_channel=None):
        self.id = uid
        self.bot = bot
        self.roles = [FakeRole(role) for role in roles]
        self.display_name = f"user-{uid}"
        self.voice = SimpleNamespace(channel=voice_channel) if voice_channel else None


class FakeAttachment:
    def __init__(self, filename="shot.png", content_type="image/png", size=1024, url="https://cdn/x.png"):
        self.filename = filename
        self.content_type = content_type
        self.size = size
        self.url = url
        self.proxy_url = ""


class FakeMessage:
    def __init__(self, guild, channel, author, attachments, mid=1, content=""):
        self.guild = guild
        self.channel = channel
        self.author = author
        self.attachments = attachments
        self.id = mid
        self.content = content
        self.jump_url = f"https://discord.com/channels/1/{channel.id}/{mid}"


class FakeNotifier:
    def __init__(self):
        self.media: list[MediaNotification] = []

    def send_media(self, media):
        self.media.append(media)


def make(kind, public=True, in_voice=True, attachments=None, **cfg):
    channel = FakeChannel(FakeGuild(public), kind=kind, public=public)
    member = FakeMember(voice_channel=channel if in_voice else None)
    channel.guild._member = member
    message = FakeMessage(
        channel.guild,
        channel,
        member,
        attachments or [FakeAttachment()],
        **{k: v for k, v in cfg.items() if k in ("mid", "content")},
    )
    notifier = FakeNotifier()
    extra = {k: v for k, v in cfg.items() if k not in ("mid", "content")}
    extra.setdefault("shots_cooldown_seconds", 0)
    config = Config(guild_id=1, watch_role_ids={ROLE_ID}, **extra)
    watcher = Watcher(config, notifier, None)
    return watcher, notifier, message, channel, member


def run(watcher, message):
    asyncio.run(watcher.on_message(message))


def case(name, watcher, message, expect: int):
    run(watcher, message)
    got = len(watcher.notifier.media)
    assert got == expect, f"{name}: ждал {expect}, получил {got}"
    print(f"{name} ... ok")
    return watcher.notifier.media


# 1. Текстовый чат войса, человек в войсе
w, _, msg, _, _ = make(discord.ChannelType.voice)
media = case("войс-чат, картинка", w, msg, 1)
assert len(media[0].items) == 1 and media[0].items[0].is_photo

# 2. Публичный текстовый канал
w, _, msg, _, _ = make(discord.ChannelType.text, public=True)
case("публичный текст", w, msg, 1)

# 3. Приватный текстовый канал — тишина
w, _, msg, _, _ = make(discord.ChannelType.text, public=False)
case("приватный текст", w, msg, 0)

# 4. Человек не в войсе — тишина
w, _, msg, _, _ = make(discord.ChannelType.voice, in_voice=False)
case("не в войсе", w, msg, 0)

# 5. Без роли — тишина
w, _, msg, channel, member = make(discord.ChannelType.voice)
member.roles = []
case("без роли", w, msg, 0)

# 6. Бот — тишина
w, _, msg, _, member = make(discord.ChannelType.voice)
member.bot = True
case("бот", w, msg, 0)

# 7. Игнор-лист — тишина
w, _, msg, _, member = make(discord.ChannelType.voice, ignore_user_ids={member_id := 100})
case("игнор", w, msg, 0)

# 8. Не картинка (pdf) — тишина
w, _, msg, _, _ = make(
    discord.ChannelType.voice,
    attachments=[FakeAttachment("doc.pdf", "application/pdf", url="https://cdn/doc.pdf")],
)
case("pdf", w, msg, 0)

# 9. Три картинки — три вложения
w, _, msg, _, _ = make(
    discord.ChannelType.text,
    attachments=[
        FakeAttachment(f"shot{i}.png", url=f"https://cdn/{i}.png") for i in range(3)
    ],
)
media = case("три картинки", w, msg, 1)
assert len(media[0].items) == 3, len(media[0].items)

# 10. Лимит max_images
w, _, msg, _, _ = make(
    discord.ChannelType.text,
    attachments=[FakeAttachment(f"shot{i}.png", url=f"https://cdn/{i}.png") for i in range(5)],
    shots_max_images=2,
)
media = case("лимит картинок", w, msg, 1)
assert len(media[0].items) == 2, len(media[0].items)

# 11. Треды не трогаем
w, _, msg, _, _ = make(discord.ChannelType.public_thread)
case("тред", w, msg, 0)

# 12. Дубликат message.id
w, _, msg, _, _ = make(discord.ChannelType.voice)
case("первый раз", w, msg, 1)
run(w, msg)
assert len(w.notifier.media) == 1, "дубликат прошёл"
print("дубликат message.id ... ok")

# 13. Кулдаун на канал
w, _, msg, _, _ = make(discord.ChannelType.voice, shots_cooldown_seconds=60)
case("кулдаун: первый", w, msg, 1)
msg2 = FakeMessage(msg.guild, msg.channel, msg.author, [FakeAttachment()], mid=2)
run(w, msg2)
assert len(w.notifier.media) == 1, "кулдаун не сработал"
print("кулдаун канала ... ok")

# 14. gif уходит документом, не фото
w, _, msg, _, _ = make(
    discord.ChannelType.voice,
    attachments=[FakeAttachment("anim.gif", "image/gif", url="https://cdn/a.gif")],
)
media = case("gif", w, msg, 1)
assert media[0].items[0].is_photo is False

# 15. Только чаты войсов
w, _, msg, _, _ = make(discord.ChannelType.text, shots_channels="voice_only")
case("режим voice_only", w, msg, 0)

# 16. Только публичные текстовые
w, _, msg, _, _ = make(discord.ChannelType.voice, shots_channels="public_only")
case("режим public_only", w, msg, 0)

print("screenshots ok")
