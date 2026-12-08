import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main
from main import Config, Notification, Watcher, VoiceSnapshot


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id


class FakeChannel:
    def __init__(self, cid, name):
        self.id = cid
        self.name = name


class FakeGuild:
    def __init__(self, gid):
        self.id = gid
        self.afk_channel = None

    def get_channel(self, cid):
        return CHANNELS.get(cid)


CHANNELS = {1: FakeChannel(1, "general"), 2: FakeChannel(2, "gaming"), 3: FakeChannel(3, "afk")}
GUILD = FakeGuild(999)


class FakeMember:
    def __init__(self, uid, name, roles=(), bot=False):
        self.id = uid
        self.display_name = name
        self.roles = [FakeRole(r) for r in roles]
        self.bot = bot
        self.guild = GUILD


@dataclass
class FakeState:
    channel: object = None
    self_stream: bool = False
    self_video: bool = False


class CollectingNotifier:
    def __init__(self):
        self.items = []

    def send(self, n: Notification):
        self.items.append(n)


def make_watcher(**overrides):
    kwargs = dict(
        guild_id=999,
        watch_role_ids={7},
        merge_window_seconds=0.05,
        cooldown_seconds=0,
        move_cooldown_seconds=0,
        stream_cooldown_seconds=0,
        min_send_interval_seconds=0,
    )
    kwargs.update(overrides)
    cfg = Config(**kwargs)
    notifier = CollectingNotifier()
    w = Watcher(cfg, notifier, None)
    w.channel_allowed = lambda ch: ch is not None  # все каналы считаем публичными
    w._guild = GUILD
    return w, notifier


def titles(notifier):
    return [n.title for n in notifier.items]


async def scenario_join_only():
    w, n = make_watcher()
    m = FakeMember(1, "Alice", roles=[7])
    w._states[1] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    assert n.items == [], "заход не должен уходить до истечения окна"
    await asyncio.sleep(0.15)
    assert titles(n) == ["🔊 В войсе"], titles(n)
    print("join-only ....... ok")


async def scenario_join_then_demo():
    w, n = make_watcher()
    m = FakeMember(2, "Bob", roles=[7])
    w._states[2] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await w.on_voice_state(
        m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[1], self_stream=True)
    )
    await asyncio.sleep(0.15)
    assert titles(n) == ["🖥️ ДЕМКА — зашёл и включил"], titles(n)
    assert "зашёл" in n.items[0].body and "демку" in n.items[0].body
    print("join+stream ..... ok (одно сообщение)")


async def scenario_demo_later():
    w, n = make_watcher()
    m = FakeMember(3, "Carol", roles=[7])
    w._states[3] = VoiceSnapshot(channel_id=1)
    await w.on_voice_state(
        m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[1], self_stream=True)
    )
    assert titles(n) == ["🔴 ДЕМКА"], titles(n)
    await asyncio.sleep(0.15)
    assert titles(n) == ["🔴 ДЕМКА"], titles(n)
    print("stream-later .... ok (сразу, одно сообщение)")


async def scenario_duplicate_event():
    w, n = make_watcher()
    m = FakeMember(4, "Dave", roles=[7])
    w._states[4] = VoiceSnapshot(channel_id=1)
    before = FakeState(channel=CHANNELS[1])
    after = FakeState(channel=CHANNELS[1])
    await w.on_voice_state(m, before, after)
    await w.on_voice_state(m, before, after)
    await asyncio.sleep(0.15)
    assert n.items == [], titles(n)
    print("duplicate ....... ok (ничего не шлём)")


async def scenario_move():
    w, n = make_watcher()
    m = FakeMember(5, "Eve", roles=[7])
    w._states[5] = VoiceSnapshot(channel_id=1)
    await w.on_voice_state(
        m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[2])
    )
    await asyncio.sleep(0.15)
    assert titles(n) == ["↔️ Перешёл"], titles(n)
    assert "#general" in n.items[0].body and "#gaming" in n.items[0].body
    print("move ............ ok")


async def scenario_not_watched():
    w, n = make_watcher()
    m = FakeMember(6, "Mallory", roles=[8])
    w._states[6] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await w.on_voice_state(
        m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[1], self_stream=True)
    )
    await asyncio.sleep(0.15)
    assert n.items == [], titles(n)
    print("not-watched ..... ok")


async def scenario_leave_cancels_pending():
    w, n = make_watcher()
    m = FakeMember(7, "Frank", roles=[7])
    w._states[7] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await w.on_voice_state(m, FakeState(channel=CHANNELS[1]), FakeState(channel=None))
    await asyncio.sleep(0.15)
    assert n.items == [], titles(n)
    print("leave-cancel .... ok")


async def scenario_bot_ignored():
    w, n = make_watcher()
    m = FakeMember(8, "Botty", roles=[7], bot=True)
    w._states[8] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await asyncio.sleep(0.15)
    assert n.items == [], titles(n)
    print("bot-ignored ..... ok")


async def scenario_leave_notify():
    w, n = make_watcher(notify_leave=True)
    m = FakeMember(9, "Grace", roles=[7])
    w._states[9] = VoiceSnapshot(channel_id=1)
    await w.on_voice_state(m, FakeState(channel=CHANNELS[1]), FakeState(channel=None))
    assert titles(n) == ["🚪 Вышел"], titles(n)
    print("leave-notify .... ok")


async def scenario_move_not_blocked_by_join():
    # Общий кулдаун 20 с не должен глушить переход между войсами
    w, n = make_watcher(cooldown_seconds=20, move_cooldown_seconds=0)
    m = FakeMember(10, "Heidi", roles=[7])
    w._states[10] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await asyncio.sleep(0.15)
    assert titles(n) == ["🔊 В войсе"], titles(n)
    await w.on_voice_state(m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[2]))
    await asyncio.sleep(0.15)
    assert titles(n) == ["🔊 В войсе", "↔️ Перешёл"], titles(n)
    print("move-vs-join .... ok (разные кулдауны)")


async def scenario_demo_not_blocked_by_join():
    w, n = make_watcher(cooldown_seconds=20, stream_cooldown_seconds=0)
    m = FakeMember(11, "Ivan", roles=[7])
    w._states[11] = VoiceSnapshot()
    await w.on_voice_state(m, FakeState(), FakeState(channel=CHANNELS[1]))
    await asyncio.sleep(0.15)
    await w.on_voice_state(
        m, FakeState(channel=CHANNELS[1]), FakeState(channel=CHANNELS[1], self_stream=True)
    )
    assert titles(n) == ["🔊 В войсе", "🔴 ДЕМКА"], titles(n)
    print("demo-vs-join .... ok (разные кулдауны)")


async def main_test():
    await scenario_join_only()
    await scenario_join_then_demo()
    await scenario_demo_later()
    await scenario_duplicate_event()
    await scenario_move()
    await scenario_not_watched()
    await scenario_leave_cancels_pending()
    await scenario_bot_ignored()
    await scenario_leave_notify()
    await scenario_move_not_blocked_by_join()
    await scenario_demo_not_blocked_by_join()
    print("\nвсе сценарии прошли")


if __name__ == "__main__":
    asyncio.run(main_test())
