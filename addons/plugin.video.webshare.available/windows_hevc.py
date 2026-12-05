"""Temporary DXVA override for an explicitly enabled managed HEVC session."""
import json
import os
from pathlib import Path
import time


SETTING = 'videoplayer.usedxva2'
LEASE = 'windows-hevc-decoder.json'
START_GRACE = 30
STOP_GRACE = 2


class SoftwareHEVC:
    def __init__(self, path, rpc):
        self.path = Path(path) / LEASE
        self.rpc = rpc
        self.idle_since = None
        self.checked = 0
        self.saw_playback = False

    def prepare(self):
        if self.path.is_file():
            return
        if self.rpc('Player.GetActivePlayers'):
            return
        if self.rpc('Settings.GetSettingValue', {'setting': SETTING}) != {'value': True}:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open('x', encoding='utf-8') as stream:
                json.dump({'started': time.time(), 'dxva': True}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            return
        if not self.rpc('Settings.SetSettingValue', {'setting': SETTING, 'value': False}):
            raise RuntimeError('Kodi did not enable compatibility for HEVC')

    def tick(self, active, transitioning):
        # Check at most once per second and only from Kodi's service.
        now = time.monotonic()
        if now < self.checked:
            return
        self.checked = now + 1
        if not self.path.is_file():
            self.saw_playback = False
            self.idle_since = None
            return
        if active or transitioning:
            self.saw_playback |= bool(active)
            self.idle_since = None
            return
        if self.idle_since is None:
            self.idle_since = now
            return
        if now - self.idle_since < STOP_GRACE:
            return
        try:
            with self.path.open(encoding='utf-8') as stream:
                saved = json.load(stream)
            if saved.get('dxva') is not True:
                return
            age = time.time() - float(saved['started'])
            if not self.saw_playback and 0 <= age < START_GRACE:
                return
            if self.rpc('Player.GetActivePlayers'):
                return
            if self.rpc('Settings.GetSettingValue', {'setting': SETTING}) != {'value': True}:
                if not self.rpc('Settings.SetSettingValue', {'setting': SETTING, 'value': True}):
                    return
            if self.rpc('Settings.GetSettingValue', {'setting': SETTING}) == {'value': True}:
                self.path.unlink(missing_ok=True)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError):
            return
