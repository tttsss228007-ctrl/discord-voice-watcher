# Smoke-тест игнор-листа: люди с ролью, но в ignore_user_ids, не пасутся.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from main import Config, Watcher

IGNORED = (443692651963875338, 858773854275895317, 531496150310715402, 753837527609114724)


class FakeMember:
    def __init__(self, uid, roles, bot=False):
        self.id = uid
        self.bot = bot
        self._roles = set(roles)

    @property
    def roles(self):
        return [type("R", (), {"id": role})() for role in self._roles]


cfg = Config(guild_id=1, watch_role_ids={7}, ignore_user_ids=set(IGNORED))
watcher = Watcher(cfg, None, None)

for user_id in IGNORED:
    assert watcher.is_watched(FakeMember(user_id, {7})) is False, user_id
print("игнор (с ролью) .... ok")

assert watcher.is_watched(FakeMember(999, {7})) is True
print("обычный с ролью ..... ok")

assert watcher.is_watched(FakeMember(998, {8})) is False
print("без роли ............ ok")
