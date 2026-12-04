"""Apply installed releases at idle and recover the last working local setup."""
import hashlib
import json
import os
import shutil
import time
from datetime import datetime

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

import maintenance as m


IDLE_SECONDS = 15
HUBS = (10000, 11101, 11102, 11103, 11104)


def addon_version(addon):
    try:
        return m.rpc('Addons.GetAddonDetails', {
            'addonid': addon, 'properties': ['version'],
        })['addon']['version']
    except RuntimeError:
        return ''


SKIN = 'skin.arctic.fuse.3'
DEFAULT_SKIN = 'skin.estuary'
NO_WINDOW = (0, 9999)
SKIN_RECOVERY_DELAY = 3
STARTUP_CHECKED = 'Family.Skin.StartupChecked'
SKIN_LOAD_FAILURE = b"failed to load requested skin 'skin.arctic.fuse.3'"
UI_FLAGS = ('Family.Search.Active', 'Family.SearchOpening', 'Family.Card.Active',
            'Family.Card.Depth', 'Family.UI.State')


class SkinRecovery:
    """Recover the menu, then try Arctic once after a detected fallback."""

    def __init__(self):
        self.invalid_since = None
        self.requested = False
        self.restore_until = None
        self.preview_until = None
        self.confirmed = False
        self.tried = False
        self.failure_reason = ''
        self.log_start = None
        self.fallback_check_at = 0
        self.last_recovery = m.read_json(os.path.join(m.PROFILE, 'skin-recovery.json'))
        self.startup_attempt = False
        self.fallback_event = (self.last_recovery.get('fallback_event', '')
                               if self.last_recovery.get('stage') != 'arctic_fallback_detected' else '')

    @staticmethod
    def blocked():
        return (xbmcgui.getCurrentWindowDialogId() not in NO_WINDOW
                or m.HOME.getProperty('Family.Setup.InProgress')
                or m.HOME.getProperty('Family.Setup.SkinPreview')
                or m.HOME.getProperty('Family.PauseMenu')
                or xbmc.getCondVisibility('System.IsInScreenSaver | System.ScreenSaverActive | System.DPMSActive')
                or m.rpc('Player.GetActivePlayers'))

    @staticmethod
    def notify(message):
        xbmcgui.Dialog().notification('Rodinné kino – vzhled', message, time=10000, sound=False)

    def tick(self):
        window = xbmcgui.getCurrentWindowId()
        skin = xbmc.getSkinDir()
        if self.preview_until is not None:
            self.check_preview(window, skin)
            return
        if window not in NO_WINDOW:
            if self.requested:
                self.record('home_opened' if window == 10000 else 'window_opened', skin)
                if window == 10000 and skin == DEFAULT_SKIN and not self.tried:
                    self.schedule_restore()
                elif window == 10000 and skin == SKIN:
                    self.notify('Kodi znovu otevřelo hlavní nabídku.')
            self.invalid_since = None
            self.requested = False
            if window in HUBS and skin != DEFAULT_SKIN and xbmcgui.getCurrentWindowDialogId() in NO_WINDOW:
                if not m.HOME.getProperty(STARTUP_CHECKED):
                    m.HOME.setProperty(STARTUP_CHECKED, 'true')
                if skin == SKIN:
                    self.tried = False
                    self.startup_attempt = False
            if window == 10000 and skin == DEFAULT_SKIN and not self.tried and self.restore_until is None:
                self.detect_fallback()
            if self.restore_until is not None:
                self.try_restore(window, skin)
            return
        if self.requested:
            return
        if skin not in (SKIN, DEFAULT_SKIN) or self.blocked():
            self.invalid_since = None
            return
        now = time.monotonic()
        if self.invalid_since is None:
            self.invalid_since = now
        elif now - self.invalid_since >= SKIN_RECOVERY_DELAY and self.clear_orphaned_ui(window):
            self.requested = True
            xbmc.executebuiltin('ActivateWindow(Home)')
            self.record('no_active_window', skin)

    def schedule_restore(self):
        self.restore_until = time.monotonic() + 90
        self.notify('Kodi přešlo na výchozí vzhled. Rodinné kino zkusí Arctic Fuse obnovit.')

    def detect_fallback(self):
        # Kodi can open Estuary Home itself before the service sees a blank
        # window. Require evidence of a failed Arctic load, not just Estuary.
        now = time.monotonic()
        if now < self.fallback_check_at:
            return
        self.fallback_check_at = now + 5
        if self.blocked():
            return
        event, arctic_loaded = self.arctic_log_state()
        if event and event != self.fallback_event:
            self.startup_attempt = False
            m.HOME.setProperty(STARTUP_CHECKED, 'true')
            self.fallback_event = event
            self.record('arctic_fallback_detected', DEFAULT_SKIN)
            self.schedule_restore()
        elif not m.HOME.getProperty(STARTUP_CHECKED):
            if not event and not arctic_loaded and self.resume_after_restart():
                return
            m.HOME.setProperty(STARTUP_CHECKED, 'true')

    def resume_after_restart(self):
        # Kodi rotates its log on each launch. A recognized previous failure
        # can survive one restart even if the addon never got to see it live.
        previous, arctic_loaded = self.arctic_log_state('kodi.old.log')
        prior = self.last_recovery
        retryable = (
            prior.get('active_skin') == DEFAULT_SKIN
            and not prior.get('startup_attempt')
            and prior.get('stage') in (
                'arctic_fallback_detected', 'arctic_startup_detected',
                'arctic_restore_started', 'arctic_restore_failed',
            )
        )
        already_retried = (
            prior.get('startup_attempt')
            and (prior.get('fallback_event') == previous
                 or prior.get('stage') == 'arctic_restore_started')
        )
        if arctic_loaded or already_retried or not (previous or retryable):
            return False
        self.startup_attempt = True
        self.fallback_event = previous or self.fallback_event
        self.record('arctic_startup_detected', DEFAULT_SKIN)
        self.schedule_restore()
        return True

    @staticmethod
    def clear_orphaned_ui(window):
        if not any(m.HOME.getProperty(flag) for flag in ('Family.Search.Active', 'Family.Card.Active')):
            return True
        # The Python window id is the base window. JSON-RPC also exposes a
        # still active modeless search/card window, which we must not close.
        try:
            visible = m.rpc('GUI.GetProperties', {'properties': ['currentwindow']})['currentwindow']['id']
        except (RuntimeError, KeyError, TypeError):
            return False
        if visible != window:
            return False
        for flag in UI_FLAGS:
            m.HOME.clearProperty(flag)
        return True

    def try_restore(self, window, skin):
        if skin != DEFAULT_SKIN:
            self.restore_until = None
            return
        if time.monotonic() >= self.restore_until:
            self.restore_until = None
            if self.startup_attempt:
                m.HOME.setProperty(STARTUP_CHECKED, 'true')
            return
        if (window != 10000 or xbmc.getGlobalIdleTime() < SKIN_RECOVERY_DELAY or self.blocked()
                or not self.clear_orphaned_ui(window)):
            return
        self.restore_until = None
        self.tried = True
        m.HOME.setProperty(STARTUP_CHECKED, 'true')
        changes = m.read_json(os.path.join(m.PROFILE, 'changes.json'))
        try:
            addon = m.rpc('Addons.GetAddonDetails', {
                'addonid': SKIN, 'properties': ['version', 'enabled'],
            })['addon']
        except (RuntimeError, KeyError):
            addon = {}
        if not changes.get('skin_version'):
            self.finish_preview('arctic_unavailable', skin, 'skin_not_configured')
            return
        if not addon or not addon.get('enabled'):
            self.finish_preview('arctic_unavailable', skin, 'skin_disabled' if addon else 'skin_missing')
            return
        try:
            self.log_start = os.path.getsize(self.kodi_log())
        except FileNotFoundError:
            self.log_start = 0
        except OSError:
            self.log_start = None
        self.preview_until = time.monotonic() + 15
        m.HOME.setProperty('Family.Setup.SkinPreview', 'recovery')
        self.record('arctic_restore_started', skin)
        try:
            if m.rpc('Settings.SetSettingValue', {'setting': 'lookandfeel.skin', 'value': SKIN}):
                return
        except RuntimeError:
            pass
        self.finish_preview('arctic_restore_failed', skin, 'skin_setting_rejected')

    def check_preview(self, window, skin):
        dialog = xbmcgui.getCurrentWindowDialogId()
        # This is the native preview requested above. Confirm only Kodi's own
        # localized Keep skin prompt for Arctic, even if it has no focus.
        expired = time.monotonic() >= self.preview_until
        if (not expired and not self.confirmed and skin == SKIN and dialog == 10100
                and xbmc.getCondVisibility('Window.IsDialogTopmost(yesnodialog)')):
            heading = xbmc.getInfoLabel('Control.GetLabel(1)')
            yes = xbmc.getInfoLabel('Control.GetLabel(11)')
            if heading and yes and heading == xbmc.getLocalizedString(13123) and yes == xbmc.getLocalizedString(107):
                self.confirmed = True
                xbmc.executebuiltin('SendClick(10100,11)')
        if skin == SKIN and dialog in NO_WINDOW and window in HUBS and (self.confirmed or expired):
            self.finish_preview('arctic_restored', skin)
        elif expired:
            reason = self.kodi_load_failure()
            if not reason:
                if skin == DEFAULT_SKIN:
                    reason = 'skin_reverted_after_yes' if self.confirmed else 'skin_preview_not_kept'
                else:
                    reason = 'skin_home_not_ready'
            self.finish_preview('arctic_restore_failed', skin, reason)

    @staticmethod
    def kodi_log(filename='kodi.log'):
        return os.path.join(xbmcvfs.translatePath('special://logpath/'), filename)

    def kodi_log_tail(self, start=0, filename='kodi.log'):
        try:
            with open(self.kodi_log(filename), 'rb') as log:
                log.seek(0, os.SEEK_END)
                end = log.tell()
                if end >= start:
                    log.seek(max(start, end - 131072))
                    return log.read()
        except OSError:
            pass
        return b''

    def arctic_log_state(self, filename='kodi.log'):
        failure = b''
        arctic_loaded = False
        for line in self.kodi_log_tail(filename=filename).splitlines():
            if SKIN_LOAD_FAILURE in line:
                failure = line
                arctic_loaded = False
            elif (b'load skin from:' in line and b'skin.arctic.fuse.3' in line
                  and b'(version:' in line):
                # Arctic loaded later. A subsequent manual switch is not a
                # continuation of the earlier recovery incident.
                failure = b''
                arctic_loaded = True
        event = hashlib.sha256(failure).hexdigest() if failure else ''
        return event, arctic_loaded

    def kodi_load_failure(self):
        # Use only a known Kodi message from this attempt. Never store raw
        # log lines, paths, URLs, or account details in the recovery report.
        if self.log_start is not None and SKIN_LOAD_FAILURE in self.kodi_log_tail(self.log_start):
            return 'skin_home_unreadable'
        return ''

    def finish_preview(self, stage, skin, reason=''):
        self.close()
        self.failure_reason = reason
        if reason == 'skin_home_unreadable':
            self.fallback_event = self.arctic_log_state()[0] or self.fallback_event
        self.record(stage, skin)
        if stage == 'arctic_restored':
            self.notify('Arctic Fuse je zpět. Rodinné kino obnoví svoje nabídky.')
        else:
            self.notify('Arctic Fuse se nepodařilo obnovit. Podrobnosti jsou v Kontrole rodinného kina.')

    def close(self):
        self.preview_until = None
        if m.HOME.getProperty('Family.Setup.SkinPreview') == 'recovery':
            m.HOME.clearProperty('Family.Setup.SkinPreview')

    def record(self, stage, skin):
        changes = m.read_json(os.path.join(m.PROFILE, 'changes.json'))
        detail = {
            'stage': stage, 'active_skin': skin, 'installed_arctic': addon_version(SKIN),
            'configured_arctic': changes.get('skin_version', ''),
            'installer': m.VERSION, 'time': time.time(),
        }
        if self.fallback_event:
            detail['fallback_event'] = self.fallback_event
        if self.startup_attempt and self.tried:
            detail['startup_attempt'] = True
        if self.failure_reason:
            detail.update(
                reason=self.failure_reason, window=xbmcgui.getCurrentWindowId(),
                dialog=xbmcgui.getCurrentWindowDialogId(), confirmation_sent=self.confirmed,
            )
        m.HOME.setProperty('Family.Skin.Recovery', json.dumps(detail))
        xbmc.log('FamilyRepair skin recovery: ' + json.dumps(detail), xbmc.LOGWARNING)
        try:
            m.write_json(os.path.join(m.PROFILE, 'skin-recovery.json'), detail)
        except OSError:
            pass  # The screen and Kodi log can still be recovered.


class Snapshot:
    def __init__(self, runtime_only=False):
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        self.path = os.path.join(m.PROFILE, 'update-backups', stamp)
        self.files = []
        self.settings = {}
        self.runtime_only = runtime_only

    def capture(self):
        os.makedirs(self.path)
        layout = m.read_json(os.path.join(m.PATH, 'resources', 'layout.json'))
        package = m.read_json(os.path.join(m.PATH, 'resources', 'manifest.json'))
        provider = os.path.join(m.HOME_PATH, 'addons', m.PROVIDER)
        paths = {os.path.join(provider, name) for name in package['provider_files']}
        if self.runtime_only:
            for root, dirs, names in os.walk(provider):
                dirs[:] = [name for name in dirs if name != '__pycache__']
                paths.update(os.path.join(root, name) for name in names)
            paths.add(os.path.join(m.PROFILE, 'changes.json'))
            self.capture_files(paths)
            return
        skin = xbmcvfs.translatePath('special://skin/')
        for folder in (provider, os.path.join(skin, '1080i'), m.search_skin_backup(),
                       os.path.dirname(m.streaming_template_backup(m.STREAMING_TEMPLATES[0]))):
            for root, dirs, names in os.walk(folder):
                dirs[:] = [name for name in dirs if name != '__pycache__']
                paths.update(os.path.join(root, name) for name in names)
        paths.update(m.streaming_template_path(name) for name in m.STREAMING_TEMPLATES)
        paths.update(m.streaming_template_backup(name) for name in m.STREAMING_TEMPLATES)
        for name in ('Custom_1105_Search.xml', 'Includes_Home.xml', 'Includes_Hubs.xml',
                     'Dialog_DialogKeyboard.xml', 'Dialog_DialogConfirm.xml',
                     'Includes_Info.xml', 'Includes_Layouts.xml'):
            paths.add(os.path.join(m.search_skin_backup(), name))
        nodes = os.path.join(m.USER, 'addon_data', 'script.skinvariables', 'nodes', 'skin.arctic.fuse.3')
        paths.update(os.path.join(nodes, 'skinvariables-shortcut-' + name + '.json')
                     for name in (*layout['nodes'], 'hubs', m.STREAMING_HUB + 'widgets'))
        paths.update((os.path.join(m.USER, 'keymaps', 'zz-michal-family.xml'),
                      os.path.join(skin, 'language', 'resource.language.cs_cz', 'strings.po'),
                      os.path.join(m.PROFILE, 'changes.json'),
                      os.path.join(m.USER, 'addon_data', 'plugin.video.themoviedb.helper',
                                   'reconfigured_players', 'family.webshare.json')))
        self.capture_files(paths)
        self.settings['kodi'] = {key: m.rpc('Settings.GetSettingValue', {'setting': key})['value']
                                 for key in ('general.addonupdates', 'filelists.showparentdiritems', 'locale.audiolanguage',
                                             'videoplayer.preferdefaultflag')}
        self.settings['tmdb'] = {key: xbmcaddon.Addon('plugin.video.themoviedb.helper').getSetting(key)
                                 for key in ('default_player_movies', 'default_player_episodes')}
        self.settings['trakt'] = {key: xbmcaddon.Addon('script.trakt').getSetting(key)
                                  for key in ('rate_movie', 'rate_episode', 'rate_rerate', 'last_reminder')}
        strings = (*layout['strings'], 'HomeSwitcher.1104.Type', 'HomeSwitcher.1104.Mode')
        self.settings['strings'] = {key: xbmc.getInfoLabel('Skin.String(' + key + ')') for key in strings}
        self.settings['bools'] = {key: bool(xbmc.getCondVisibility('Skin.HasSetting(' + key + ')'))
                                  for key in layout['bools']}
        m.write_json(os.path.join(self.path, 'snapshot.json'), {'files': self.files, 'settings': self.settings})

    def capture_files(self, paths):
        for index, target in enumerate(sorted({m.local_path(path) for path in paths})):
            saved = os.path.join(self.path, str(index))
            exists = os.path.isfile(target)
            if exists:
                shutil.copyfile(target, saved)
            self.files.append({'target': target, 'saved': saved, 'exists': exists})

    def restore(self):
        for entry in self.files:
            target = entry['target']
            if entry['exists']:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                temporary = target + '.family-restore'
                shutil.copyfile(entry['saved'], temporary)
                os.replace(temporary, target)
            elif os.path.isfile(target):
                os.remove(target)
        if self.runtime_only:
            xbmc.executebuiltin('UpdateLocalAddons')
            return
        for key, value in self.settings['kodi'].items():
            m.rpc('Settings.SetSettingValue', {'setting': key, 'value': value})
        for group, addon in (('tmdb', 'plugin.video.themoviedb.helper'), ('trakt', 'script.trakt')):
            for key, value in self.settings[group].items():
                xbmcaddon.Addon(addon).setSetting(key, value)
        for key, value in self.settings['strings'].items():
            xbmc.executebuiltin('Skin.SetString(' + key + ',"' + value.replace('"', '') + '")')
        for key, value in self.settings['bools'].items():
            xbmc.executebuiltin(('Skin.SetBool' if value else 'Skin.Reset') + '(' + key + ')')
        m.HOME.setProperty('SkinVariables.ShortcutsNode.Reload', str(time.time()))
        xbmc.executebuiltin('UpdateLocalAddons')
        xbmc.executebuiltin('Action(reloadkeymaps)')
        xbmc.executebuiltin('ReloadSkin()')


class Updater:
    def __init__(self):
        self.skin_recovery = SkinRecovery()
        self.next_check = 0
        self.target = None
        self.state_path = os.path.join(m.PROFILE, 'update-state.json')

    def pending(self):
        if time.monotonic() < self.next_check:
            return bool(self.target)
        self.next_check = time.monotonic() + 5
        changes = m.read_json(os.path.join(m.PROFILE, 'changes.json'))
        self.target = None
        if not changes.get('applied') or changes.get('rolled_back'):
            return False
        package = m.read_json(os.path.join(m.PATH, 'resources', 'manifest.json'))
        policy = m.read_json(os.path.join(m.PATH, 'resources', 'update-policy.json'))
        runtime_only = (policy.get('version') == m.VERSION
                        and changes.get('version') in policy.get('runtime_from', []))
        target = {'version': m.VERSION, 'provider': m.packaged_provider_version(),
                  'provider_sha256': package['provider_sha256'],
                  'skin_version': addon_version('skin.arctic.fuse.3'),
                  'runtime_only': runtime_only}
        if (changes.get('version') != target['version']
                or changes.get('provider_sha256') != target['provider_sha256']
                or (not runtime_only and changes.get('skin_version') != target['skin_version'])
                or addon_version(m.PROVIDER) != target['provider']):
            self.target = target
            m.HOME.setProperty('Family.Update.Pending', m.VERSION)
            m.HOME.setProperty('Family.Update.State', 'waiting_for_idle')
        else:
            m.HOME.clearProperty('Family.Update.Pending')
        return bool(self.target)

    def ready(self, browsing=None):
        if not self.pending():
            return False
        saved = m.read_json(self.state_path)
        if saved.get('target') == self.target and saved.get('retry_after', 0) > time.time():
            return False
        if browsing is None:
            browsing = (xbmcgui.getCurrentWindowId() in HUBS
                        and xbmcgui.getCurrentWindowDialogId() in (0, 9999))
        return (browsing and xbmc.getSkinDir() == 'skin.arctic.fuse.3'
                and not m.HOME.getProperty('Family.Setup.InProgress')
                and not m.HOME.getProperty('Family.Setup.SkinPreview')
                and not m.HOME.getProperty('Family.Card.Active')
                and not m.HOME.getProperty('Family.PauseMenu')
                and not m.rpc('Player.GetActivePlayers')
                and xbmc.getGlobalIdleTime() >= IDLE_SECONDS)

    def apply(self, backup_function):
        if not self.ready():
            return False
        runtime_only = self.target['runtime_only']
        snapshot = Snapshot(runtime_only)
        m.HOME.setProperty('Family.Setup.InProgress', 'update')
        m.HOME.setProperty('Family.Update.State', 'applying')
        captured = False
        stage = 'update_backup'
        try:
            snapshot.capture()
            captured = True
            if runtime_only:
                stage = 'update_provider'
                self.apply_runtime()
            else:
                stage = 'update_layout'
                m.apply(backup_function, restart_service=False)
            stage = 'update_commit'
            m.write_json(self.state_path, {'target': self.target, 'status': 'applied',
                                          'applied': time.time(), 'backup': snapshot.path})
            m.HOME.clearProperty('Family.Update.Pending')
            m.HOME.setProperty('Family.Update.State', 'applied')
            notification = ('Filmový doplněk byl aktualizován.' if runtime_only
                            else 'Vzhled a filmový doplněk byly aktualizovány.')
            xbmcgui.Dialog().notification('Rodinné kino', notification,
                                           time=4500, sound=False)
            return True
        except Exception as error:
            detail = m.record_failure('update', error, stage)
            restored = False
            if captured:
                try:
                    snapshot.restore()
                    restored = True
                except Exception:
                    m.HOME.setProperty('Family.Update.State', 'restore_failed')
            previous = m.read_json(self.state_path)
            attempts = previous.get('attempts', 0) + 1 if previous.get('target') == self.target else 1
            m.write_json(self.state_path, {'target': self.target, 'status': 'error',
                'error': type(error).__name__, 'stage': stage, 'attempts': attempts, 'restored': restored,
                'retry_after': time.time() + min(900, 60 * 2 ** min(attempts - 1, 4)), 'backup': snapshot.path})
            m.HOME.setProperty('Family.Update.State', 'retry_pending' if restored or not captured else 'restore_failed')
            if attempts == 1:
                xbmcgui.Dialog().notification('Rodinné kino – aktualizace', m.failure_text(detail),
                                               time=6500, sound=False)
            return False
        finally:
            m.HOME.clearProperty('Family.Service.Stop')
            m.HOME.clearProperty('Family.Setup.InProgress')
            xbmc.executebuiltin('RunScript(special://home/addons/script.michal.family.repair/service.py)')

    def apply_runtime(self):
        path = os.path.join(m.PROFILE, 'changes.json')
        changes = m.read_json(path)
        package = m.read_json(os.path.join(m.PATH, 'resources', 'manifest.json'))
        m.install_provider()
        changes.update(version=m.VERSION, provider_version=self.target['provider'],
                       provider_sha256=self.target['provider_sha256'],
                       provider_files=package['provider_files'], applied=time.time())
        m.write_json(path, changes)
