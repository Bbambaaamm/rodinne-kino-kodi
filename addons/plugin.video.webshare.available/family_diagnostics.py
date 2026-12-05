"""Optional, bounded background delivery of technical error categories."""
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import xbmc
import xbmcaddon
import xbmcvfs

import diagnostic_events as schema


PROVIDER = 'plugin.video.webshare.available'
INSTALLER = 'script.michal.family.repair'
CONSENT = 'share_technical_diagnostics'
RETENTION = 14 * 86400


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def opted_in():
    return xbmcaddon.Addon(PROVIDER).getSettingBool(CONSENT)


def connect(profile=None):
    if profile is None:
        profile = Path(xbmcvfs.translatePath(xbmcaddon.Addon(PROVIDER).getAddonInfo('profile')))
    profile.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(profile / 'technical-diagnostics.db'), timeout=.15)
    db.execute('CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, created INTEGER, payload TEXT)')
    return db


def record(event, stage='playback', error='none'):
    try:
        if event not in schema.EVENTS:
            return
        xbmc.log('FamilyDiagnostics: ' + event, xbmc.LOGINFO)
        if not opted_in():
            return
        platform = next((name for name in ('android', 'windows', 'osx', 'ios', 'linux')
                         if xbmc.getCondVisibility('System.Platform.' + name)), 'other')
        row = dict(id=uuid.uuid4().hex, event=event,
                   stage=stage if stage in schema.STAGES else 'other',
                   error=error if error in schema.ERRORS else 'other',
                   kodi=schema.version(xbmc.getInfoLabel('System.BuildVersion')),
                   addon=schema.version(xbmcaddon.Addon(INSTALLER).getAddonInfo('version')),
                   provider=schema.version(xbmcaddon.Addon(PROVIDER).getAddonInfo('version')),
                   platform=platform)
        db = connect()
        try:
            with db:
                db.execute('INSERT INTO pending VALUES (?, ?, ?)', (row['id'], int(time.time()), json.dumps(row)))
                db.execute('DELETE FROM pending WHERE rowid NOT IN '
                           '(SELECT rowid FROM pending ORDER BY rowid DESC LIMIT 100)')
        finally:
            db.close()
    except (OSError, RuntimeError, sqlite3.Error):
        pass


class Upload:
    def __init__(self):
        try:
            configuration = Path(__file__).with_name('diagnostics-endpoint.json').read_text(encoding='ascii')
            endpoint = json.loads(configuration)['endpoint']
            self.endpoint = endpoint if isinstance(endpoint, str) else ''
        except (OSError, UnicodeError, ValueError, TypeError, KeyError):
            self.endpoint = ''
        self.worker = None
        self.next_attempt = 0

    def tick(self, idle):
        if not idle or time.monotonic() < self.next_attempt or (self.worker and self.worker.is_alive()):
            return
        self.next_attempt = time.monotonic() + 300
        self.worker = threading.Thread(target=self.upload, name='FamilyDiagnosticsUpload', daemon=True)
        self.worker.start()

    def upload(self):
        try:
            parsed = urlsplit(self.endpoint)
            usable = parsed.scheme == 'https' and bool(parsed.hostname) and not any(
                (parsed.username, parsed.password, parsed.query, parsed.fragment))
            db = connect()
            try:
                with db:
                    if not opted_in():
                        db.execute('DELETE FROM pending')
                        return
                    db.execute('DELETE FROM pending WHERE created < ?', (int(time.time()) - RETENTION,))
                if not usable:
                    return
                rows = db.execute('SELECT id, payload FROM pending ORDER BY rowid LIMIT 20').fetchall()
                if not rows or not opted_in():
                    return
                payload = [row for _, value in rows if schema.valid(row := json.loads(value))]
                if payload:
                    request = Request(self.endpoint, json.dumps(payload).encode('ascii'),
                                      {'Content-Type': 'application/json'}, method='POST')
                    with build_opener(NoRedirect()).open(request, timeout=5) as response:
                        if response.status != 204:
                            return
                with db:
                    db.executemany('DELETE FROM pending WHERE id = ?', [(ident,) for ident, _ in rows])
            finally:
                db.close()
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            pass
