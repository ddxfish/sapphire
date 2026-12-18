"""Standalone test config for the twilio-voice plugin.

Puts the repo root on sys.path so plugin modules loaded by file path can still
`from core.audio import ...`. Lets `pytest plugins/twilio-voice/tests/` run alone.
The plugin dir name has a hyphen, so its modules are loaded by path, not import.
"""
import sys
from pathlib import Path

_root = Path(__file__).resolve()
while _root != _root.parent and not (_root / "core").is_dir():
    _root = _root.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

import pytest


class FakeState:
    """The plugin's state file, as a dict."""
    def __init__(self):
        self.data, self.refuse = {}, False

    def get(self, key, default=None):
        return self.data.get(key, default)

    def save(self, key, value):
        if self.refuse:
            raise OSError("the state file cannot be written")
        self.data[key] = value


@pytest.fixture(autouse=True)
def plugin_state(monkeypatch):
    """The elevate tool keeps what was used in the plugin's state. No test
    here reads or writes the real user/plugin_state/twilio-voice.json."""
    from core.plugin_loader import plugin_loader
    box = FakeState()
    monkeypatch.setattr(plugin_loader, "get_plugin_state", lambda name: box)
    return box
