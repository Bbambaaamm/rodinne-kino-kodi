"""Idle updates, failed upgrades, and recovery across service restarts."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / 'addons/script.michal.family.repair/updates.py'


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.profile = self.root / 'profile'
        self.profile.mkdir()
        self.bundle = self.root / 'bundle'
        self.user = self.root / 'userdata'
        self.skin = self.root / 'skin'
        self.provider = self.root / 'addons/plugin.video.webshare.available'
        self.properties = {}
        self.home = types.SimpleNamespace(
            getProperty=lambda key: self.properties.get(key, ''),
            setProperty=lambda key, value: self.properties.__setitem__(key, value),
            clearProperty=lambda key: self.properties.pop(key, None),
        )
        self.versions = {'skin.arctic.fuse.3': '3.5.4', 'plugin.video.webshare.available': '0.9.13'}
        self.arctic_enabled = True
        self.players = []
        self.window = 10000
        self.top_window = None
        self.dialog = 9999
        self.idle = 20
        self.skin_id = 'skin.arctic.fuse.3'
        self.setting_values = {'general.addonupdates': 0, 'filelists.showparentdiritems': False, 'locale.audiolanguage': 'Czech',
                               'videoplayer.preferdefaultflag': False}
        self.changes_path = self.profile / 'changes.json'
        self.original_changes = {'version': '1.7.0', 'applied': 1234, 'skin_version': '3.5.4'}
        self.write(self.changes_path, self.original_changes)
        self.write(self.bundle / 'resources/layout.json', {'nodes': {'homewidgets': []},
                                                           'strings': {}, 'bools': {}})
        self.package = {'provider_version': '0.9.14', 'provider_sha256': 'new-checksum',
                        'provider_files': ['addon.xml', 'core.py', 'new_module.py']}
        self.write(self.bundle / 'resources/manifest.json', self.package)
        self.provider.mkdir(parents=True)
        (self.provider / 'core.py').write_text('previous working source')
        (self.provider / 'addon.xml').write_text('<addon version="0.9.13"/>')
        (self.skin / '1080i').mkdir(parents=True)
        (self.skin / '1080i/Includes_Home.xml').write_text('<previous/>')
        self.addon = Mock()
        self.addon.getSetting.return_value = 'previous'
        self.m = types.SimpleNamespace(
            PROFILE=str(self.profile), PATH=str(self.bundle), HOME_PATH=str(self.root), USER=str(self.user),
            PROVIDER='plugin.video.webshare.available', VERSION='1.8.0', HOME=self.home,
            STREAMING_HUB='1104', STREAMING_TEMPLATES=('widgets.xml',), rpc=Mock(side_effect=self.rpc),
            read_json=self.read, write_json=self.write, packaged_provider_version=lambda: '0.9.14',
            local_path=os.path.normpath,
            search_skin_backup=lambda: str(self.profile / 'search-before/3.5.4'),
            streaming_template_backup=lambda _: str(self.profile / 'templates-before/3.5.4/widgets.xml'),
            streaming_template_path=lambda name: str(self.skin / name),
            apply=Mock(side_effect=self.apply),
            record_failure=Mock(return_value={'stage': 'update_provider'}),
            failure_text=Mock(return_value='Aktualizace filmového doplňku'),
        )
        self.xbmc = types.SimpleNamespace(
            getSkinDir=lambda: self.skin_id, getInfoLabel=lambda _: '', getCondVisibility=lambda _: False,
            getGlobalIdleTime=lambda: self.idle, executebuiltin=Mock(),
            log=Mock(), LOGWARNING=2,
        )
        self.gui = types.SimpleNamespace(
            getCurrentWindowId=lambda: self.window, getCurrentWindowDialogId=lambda: self.dialog,
            Dialog=Mock(),
        )
        modules = {'maintenance': self.m, 'xbmc': self.xbmc, 'xbmcgui': self.gui,
                   'xbmcaddon': types.SimpleNamespace(Addon=lambda _: self.addon),
                   'xbmcvfs': types.SimpleNamespace(translatePath=lambda _: str(self.skin))}
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location('tested_updates', SOURCE)
            self.updates = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.updates)
        self.updater = self.updates.Updater()

    def run_service(self, wait):
        self.xbmc.Monitor = lambda: types.SimpleNamespace(
            abortRequested=lambda: False, waitForAbort=wait)
        self.m.service = Mock()
        self.backup = Mock()
        modules = {'maintenance': self.m, 'updates': self.updates, 'xbmc': self.xbmc,
                   'xbmcgui': self.gui, 'default': types.SimpleNamespace(backup=self.backup)}
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location('tested_service', SOURCE.with_name('service.py'))
            service = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(service)
            service.main()

    def write(self, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf8')

    def read(self, path):
        path = Path(path)
        return json.loads(path.read_text(encoding='utf8')) if path.exists() else {}

    def rpc(self, method, params=None):
        if method == 'Addons.GetAddonDetails':
            addon = params['addonid']
            return {'addon': {'version': self.versions[addon],
                              'enabled': addon != self.updates.SKIN or self.arctic_enabled}}
        if method == 'Player.GetActivePlayers':
            return self.players
        if method == 'GUI.GetProperties':
            visible = self.window if self.top_window is None else self.top_window
            return {'currentwindow': {'id': visible}}
        if method == 'Settings.GetSettingValue':
            return {'value': self.setting_values[params['setting']]}
        if method == 'Settings.SetSettingValue':
            self.setting_values[params['setting']] = params['value']
            return True
        raise AssertionError(method)

    def apply(self, backup, restart_service=True):
        self.write(self.changes_path, {'version': '1.8.0', 'applied': time.time(),
            'provider_sha256': 'new-checksum', 'provider_version': '0.9.14', 'skin_version': '3.5.4'})
        self.versions[self.m.PROVIDER] = '0.9.14'

    def mark_current(self):
        self.apply(None)

    def test_new_profile_waits_for_explicit_first_install(self):
        self.write(self.changes_path, {})
        self.assertFalse(self.updater.pending())

    def test_rolled_back_setup_is_not_reinstalled(self):
        self.write(self.changes_path, {**self.original_changes, 'rolled_back': True})
        self.assertFalse(self.updater.pending())

    def test_current_release_does_not_reapply(self):
        self.mark_current()
        self.assertFalse(self.updater.pending())

    def test_release_upgrade_is_pending(self):
        self.assertTrue(self.updater.pending())
        self.assertEqual(self.updater.target['version'], '1.8.0')

    def test_old_provider_is_upgraded_after_leaving_the_addon_dialog(self):
        self.window, self.dialog = 10040, 10146
        self.write(self.bundle / 'resources/update-policy.json',
                   {'version': self.m.VERSION, 'runtime_from': [self.original_changes['version']]})
        self.m.install_provider = Mock(
            side_effect=lambda: self.versions.update({self.m.PROVIDER: '0.9.14'}))

        def back_to_home(_delay):
            self.assertEqual(self.versions[self.m.PROVIDER], '0.9.13')
            self.m.install_provider.assert_not_called()
            self.window, self.dialog = 10000, 9999
            return False

        self.run_service(back_to_home)
        self.m.service.assert_not_called()
        self.m.install_provider.assert_called_once_with()
        self.assertEqual(self.read(self.changes_path)['provider_version'], '0.9.14')
        self.assertEqual(self.properties['Family.Update.State'], 'applied')
        self.m.apply.assert_not_called()

    def test_provider_upgrade_waits_while_video_is_playing(self):
        self.players = [{'playerid': 1, 'type': 'video'}]
        self.run_service(lambda _: True)
        self.m.service.assert_not_called()
        self.m.apply.assert_not_called()
        self.assertEqual(self.read(self.changes_path), self.original_changes)

    def test_current_provider_starts_normal_service(self):
        self.mark_current()
        self.run_service(lambda _: self.fail('Current version should not wait'))
        self.m.service.assert_called_once()

    def test_missing_window_reopens_home_once_and_records_outcome(self):
        for active_skin in (self.updates.SKIN, self.updates.DEFAULT_SKIN):
            with self.subTest(skin=active_skin):
                recovery = self.updates.SkinRecovery()
                self.skin_id, self.window = active_skin, 9999
                self.xbmc.executebuiltin.reset_mock()
                self.gui.Dialog.return_value.notification.reset_mock()
                with patch.object(self.updates.time, 'monotonic', side_effect=[100, 102, 103]):
                    recovery.tick()
                    recovery.tick()
                    self.xbmc.executebuiltin.assert_not_called()
                    recovery.tick()
                recovery.tick()
                self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')
                record = self.profile / 'skin-recovery.json'
                self.assertEqual(self.read(record)['stage'], 'no_active_window')
                self.window, self.idle = 10000, 0
                recovery.tick()
                recovery.tick()
                self.assertEqual(self.read(record)['stage'], 'home_opened')
                self.assertEqual(self.read(record)['active_skin'], active_skin)
                self.assertEqual(self.read(record)['installed_arctic'], '3.5.4')
                self.gui.Dialog.return_value.notification.assert_called_once()
                if active_skin == self.updates.DEFAULT_SKIN:
                    self.assertIn('výchozí vzhled',
                                  self.gui.Dialog.return_value.notification.call_args.args[1])
                self.assertFalse(any(call.args[0] == 'Settings.SetSettingValue'
                                     for call in self.m.rpc.call_args_list))

    def test_screensaver_playback_and_confirmation_interrupt_recovery_timer(self):
        for reason in ('screensaver', 'video', 'audio', 'dialog', 'preview', 'setup'):
            with self.subTest(reason=reason):
                self.window, self.dialog = 9999, 9999
                self.players = []
                self.properties.clear()
                self.xbmc.getCondVisibility = lambda _: False
                self.xbmc.executebuiltin.reset_mock()
                recovery = self.updates.SkinRecovery()
                with patch.object(self.updates.time, 'monotonic', return_value=100):
                    recovery.tick()
                if reason == 'screensaver':
                    self.xbmc.getCondVisibility = lambda condition: 'ScreenSaver' in condition
                elif reason in ('video', 'audio'):
                    self.players = [{'playerid': 1, 'type': reason}]
                elif reason == 'dialog':
                    self.dialog = 10100
                elif reason == 'preview':
                    self.properties['Family.Setup.SkinPreview'] = 'true'
                else:
                    self.properties['Family.Setup.InProgress'] = 'true'
                with patch.object(self.updates.time, 'monotonic', return_value=110):
                    recovery.tick()
                self.xbmc.executebuiltin.assert_not_called()
                self.assertIsNone(recovery.invalid_since)

    def test_valid_menu_and_startup_animation_do_not_trigger_recovery(self):
        self.skin_id = self.updates.DEFAULT_SKIN
        recovery = self.updates.SkinRecovery()
        for window in (12999, 10004, 10000):
            self.window = window
            recovery.tick()
        self.xbmc.executebuiltin.assert_not_called()
        self.gui.Dialog.assert_not_called()
        self.assertFalse((self.profile / 'skin-recovery.json').exists())

    def test_fallback_is_recovered_while_the_bundled_provider_is_still_pending(self):
        self.window, self.skin_id = 9999, self.updates.DEFAULT_SKIN
        clock = [100]

        def advance(_delay):
            clock[0] += 1
            if clock[0] == 104:
                self.window, self.idle = 10000, 0
            return clock[0] >= 105

        with patch.object(self.updates.time, 'monotonic', side_effect=lambda: clock[0]):
            self.run_service(advance)
        self.m.service.assert_not_called()
        self.m.apply.assert_not_called()
        self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['stage'], 'home_opened')

    def recover_estuary(self):
        recovery = self.updates.SkinRecovery()
        self.window, self.skin_id = 9999, self.updates.DEFAULT_SKIN
        with patch.object(self.updates.time, 'monotonic', side_effect=[100, 103]):
            recovery.tick()
            recovery.tick()
        self.window, self.idle = 10000, 0
        with patch.object(self.updates.time, 'monotonic', return_value=104):
            recovery.tick()
        return recovery

    def begin_auto_preview(self, recovery):
        self.idle = 4
        with patch.object(self.updates.time, 'monotonic', return_value=108):
            recovery.tick()
        self.m.rpc.assert_any_call('Settings.SetSettingValue',
                                   {'setting': 'lookandfeel.skin', 'value': self.updates.SKIN})
        self.assertEqual(self.properties['Family.Setup.SkinPreview'], 'recovery')

    def test_estuary_fallback_restores_arctic_and_confirms_only_its_own_dialog(self):
        recovery = self.recover_estuary()
        self.begin_auto_preview(recovery)
        self.skin_id = self.updates.SKIN
        self.dialog = 10100
        self.xbmc.getCondVisibility = lambda label: label == 'Window.IsDialogTopmost(yesnodialog)'
        self.xbmc.getLocalizedString = {13123: 'Ponechat vzhled?', 107: 'Ano'}.get
        controls = {'Control.GetLabel(1)': 'Přihlásit se?', 'Control.GetLabel(11)': 'Ano'}
        self.xbmc.getInfoLabel = controls.get
        clock = [109]
        with patch.object(self.updates.time, 'monotonic', side_effect=lambda: clock[0]):
            recovery.tick()
            self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')
            controls['Control.GetLabel(1)'] = 'Ponechat vzhled?'
            self.dialog = 10138
            recovery.tick()
            self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')
            self.dialog = 10100
            recovery.tick()
            recovery.tick()
            self.assertEqual(self.xbmc.executebuiltin.call_count, 2)
            self.xbmc.executebuiltin.assert_called_with('SendClick(10100,11)')
            self.window, self.dialog = 12999, 9999
            recovery.tick()
            self.assertIn('Family.Setup.SkinPreview', self.properties)
            self.window = 10000
            recovery.tick()
        self.assertNotIn('Family.Setup.SkinPreview', self.properties)
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['stage'], 'arctic_restored')
        self.assertIn('Arctic Fuse je zpět', self.gui.Dialog.return_value.notification.call_args.args[1])

    def test_failed_automatic_preview_leaves_estuary_and_does_not_repeat(self):
        recovery = self.recover_estuary()
        self.begin_auto_preview(recovery)
        with patch.object(self.updates.time, 'monotonic', return_value=124):
            recovery.tick()
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['stage'], 'arctic_restore_failed')
        self.assertEqual(self.skin_id, self.updates.DEFAULT_SKIN)
        self.assertNotIn('Family.Setup.SkinPreview', self.properties)
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['reason'], 'skin_preview_not_kept')
        self.assertIn('Kontrole rodinného kina', self.gui.Dialog.return_value.notification.call_args.args[1])
        self.window = 9999
        with patch.object(self.updates.time, 'monotonic', side_effect=[125, 128]):
            recovery.tick()
            recovery.tick()
        self.window = 10000
        recovery.tick()
        self.assertEqual(sum(call.args[0] == 'Settings.SetSettingValue' for call in self.m.rpc.call_args_list), 1)
        self.assertEqual(self.xbmc.executebuiltin.call_count, 2)

    def test_recovery_tail_records_known_load_failure_without_copying_log_text(self):
        recovery = self.recover_estuary()
        log = self.skin / 'kodi.log'
        log.write_text("Old failed to load requested skin 'skin.arctic.fuse.3'\n", encoding='utf-8')
        self.begin_auto_preview(recovery)
        self.assertEqual(recovery.kodi_load_failure(), '')
        with log.open('a', encoding='utf-8') as output:
            output.write("New failed to load requested skin 'skin.arctic.fuse.3' https://example.invalid/private\n")
        with patch.object(self.updates.time, 'monotonic', return_value=124):
            recovery.tick()
        record = self.profile / 'skin-recovery.json'
        self.assertEqual(self.read(record)['reason'], 'skin_home_unreadable')
        self.assertEqual(self.read(record)['window'], 10000)
        self.assertFalse(self.read(record)['confirmation_sent'])
        self.assertNotIn('private', record.read_text())
        self.assertNotIn('https://', str(self.xbmc.log.call_args_list))

    def test_automatic_preview_waits_for_playback_and_user_navigation(self):
        recovery = self.recover_estuary()
        self.idle = 8
        self.players = [{'playerid': 1, 'type': 'video'}]
        self.window = 10000
        with patch.object(self.updates.time, 'monotonic', return_value=109):
            recovery.tick()
        self.players = []
        self.window = 10040
        with patch.object(self.updates.time, 'monotonic', return_value=115):
            recovery.tick()
        self.assertFalse(any(c.args[0] == 'Settings.SetSettingValue' for c in self.m.rpc.call_args_list))
        self.window = 10000
        self.begin_auto_preview(recovery)

    def test_disabled_arctic_is_not_reinstalled_or_forced(self):
        recovery = self.recover_estuary()
        self.arctic_enabled = False
        self.idle = 4
        with patch.object(self.updates.time, 'monotonic', return_value=108):
            recovery.tick()
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['stage'], 'arctic_unavailable')
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['reason'], 'skin_disabled')
        self.assertFalse(any(c.args[0] == 'Settings.SetSettingValue' for c in self.m.rpc.call_args_list))
        self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')

    def record_native_fallback(self, followup=''):
        self.window, self.skin_id = 10000, self.updates.DEFAULT_SKIN
        (self.skin / 'kodi.log').write_text(
            "23:34:36 error: failed to load requested skin 'skin.arctic.fuse.3'\n" + followup,
            encoding='utf-8')

    def test_kodi_can_open_estuary_home_before_recovery_ever_sees_a_blank_screen(self):
        self.record_native_fallback()
        recovery = self.updates.SkinRecovery()
        self.idle = 0
        with patch.object(self.updates.time, 'monotonic', return_value=100):
            recovery.tick()
        record = self.profile / 'skin-recovery.json'
        self.assertEqual(self.read(record)['stage'], 'arctic_fallback_detected')
        self.xbmc.executebuiltin.assert_not_called()
        self.begin_auto_preview(recovery)
        self.assertEqual(self.read(record)['stage'], 'arctic_restore_started')
        self.assertEqual(len(self.read(record)['fallback_event']), 64)

    def test_native_fallback_waits_for_real_dialog_then_clears_only_orphaned_flags(self):
        self.record_native_fallback()
        self.properties['Family.Card.Active'] = 'true'
        self.properties['Family.Search.Active'] = 'true'
        self.properties['Family.Search.PlaybackReturn'] = 'stored snapshot'
        self.top_window = 13001
        recovery = self.updates.SkinRecovery()
        with patch.object(self.updates.time, 'monotonic', return_value=100):
            recovery.tick()
        self.assertFalse(any(c.args[0]=='Settings.SetSettingValue' for c in self.m.rpc.call_args_list))
        self.assertIn('Family.Search.Active', self.properties)
        self.top_window = None
        self.begin_auto_preview(recovery)
        self.assertNotIn('Family.Card.Active', self.properties)
        self.assertNotIn('Family.Search.Active', self.properties)
        self.assertEqual(self.properties['Family.Search.PlaybackReturn'], 'stored snapshot')

    def test_stale_search_and_card_cannot_keep_a_blank_screen_locked(self):
        self.properties['Family.Card.Active'] = 'true'
        self.properties['Family.Search.Active'] = 'true'
        self.window = 9999
        recovery = self.updates.SkinRecovery()
        with patch.object(self.updates.time, 'monotonic', side_effect=[100, 103]):
            recovery.tick()
            recovery.tick()
        self.xbmc.executebuiltin.assert_called_once_with('ActivateWindow(Home)')
        self.assertNotIn('Family.Card.Active', self.properties)
        self.assertNotIn('Family.Search.Active', self.properties)

    def test_an_earlier_failure_does_not_override_a_later_manual_skin_switch(self):
        self.record_native_fallback(
            '23:35:10 info: load skin from: /addons/skin.arctic.fuse.3/ (version: 3.6.1)\n'
            '23:45:00 info: load skin from: /addons/skin.estuary/ (version: 4.0.0)\n')
        self.updates.SkinRecovery().tick()
        self.assertFalse(any(c.args[0]=='Settings.SetSettingValue' for c in self.m.rpc.call_args_list))
        self.gui.Dialog.assert_not_called()

    def test_service_restart_resumes_a_pending_fallback_but_does_not_repeat_an_attempt(self):
        self.record_native_fallback()
        self.idle = 0
        with patch.object(self.updates.time, 'monotonic', return_value=100):
            self.updates.SkinRecovery().tick()
        recovery = self.updates.SkinRecovery()
        self.begin_auto_preview(recovery)
        with patch.object(self.updates.time, 'monotonic', return_value=124):
            recovery.tick()
        self.assertEqual(self.read(self.profile / 'skin-recovery.json')['stage'], 'arctic_restore_failed')
        with patch.object(self.updates.time, 'monotonic', return_value=125):
            self.updates.SkinRecovery().tick()
        self.assertEqual(sum(call.args[0]=='Settings.SetSettingValue' for call in self.m.rpc.call_args_list), 1)

    def start_in_estuary(self):
        self.window, self.skin_id = 10000, self.updates.DEFAULT_SKIN
        self.idle = 0

    def test_restart_recovers_estuary_from_the_previous_kodi_session(self):
        self.start_in_estuary()
        (self.skin / 'kodi.old.log').write_text(
            "23:34:36 error: failed to load requested skin 'skin.arctic.fuse.3'\n", encoding='utf-8')
        recovery = self.updates.SkinRecovery()
        with patch.object(self.updates.time, 'monotonic', return_value=100):
            recovery.tick()
        record = self.profile / 'skin-recovery.json'
        self.assertEqual(self.read(record)['stage'], 'arctic_startup_detected')
        self.xbmc.executebuiltin.assert_not_called()
        self.begin_auto_preview(recovery)
        self.assertTrue(self.read(record)['startup_attempt'])

    def test_restart_resumes_persisted_failure_after_kodi_has_rotated_the_log(self):
        self.start_in_estuary()
        record = self.profile / 'skin-recovery.json'
        self.write(record, {'stage': 'arctic_restore_failed', 'active_skin': self.updates.DEFAULT_SKIN})
        self.idle = 6
        self.updates.SkinRecovery().tick()
        self.assertEqual(self.read(record)['stage'], 'arctic_restore_started')
        self.assertTrue(self.read(record)['startup_attempt'])

    def test_kodi_startup_retry_is_not_repeated_on_every_restart(self):
        self.start_in_estuary()
        old_log = self.skin / 'kodi.old.log'
        old_log.write_text("23:34:36 error: failed to load requested skin 'skin.arctic.fuse.3'\n", encoding='utf-8')
        recovery = self.updates.SkinRecovery()
        with patch.object(self.updates.time, 'monotonic', return_value=100):
            recovery.tick()
        self.begin_auto_preview(recovery)
        new_log = self.skin / 'kodi.log'
        new_log.write_text("08:14:01 error: failed to load requested skin 'skin.arctic.fuse.3'\n", encoding='utf-8')
        with patch.object(self.updates.time, 'monotonic', return_value=124):
            recovery.tick()
        new_log.replace(old_log)
        self.properties.clear()
        self.updates.SkinRecovery().tick()
        self.assertEqual(sum(call.args[0]=='Settings.SetSettingValue' for call in self.m.rpc.call_args_list), 1)
        self.assertTrue(self.read(self.profile / 'skin-recovery.json')['startup_attempt'])

    def test_previous_arctic_failure_does_not_override_a_later_manual_choice(self):
        self.start_in_estuary()
        record = self.profile / 'skin-recovery.json'
        self.write(record, {'stage': 'arctic_restore_failed', 'active_skin': self.updates.DEFAULT_SKIN})
        (self.skin / 'kodi.old.log').write_text(
            "23:34:36 error: failed to load requested skin 'skin.arctic.fuse.3'\n"
            '23:35:10 info: load skin from: /addons/skin.arctic.fuse.3/ (version: 3.6.1)\n'
            '23:45:00 info: load skin from: /addons/skin.estuary/ (version: 4.0.0)\n',
            encoding='utf-8')
        recovery = self.updates.SkinRecovery()
        recovery.tick()
        self.assertIsNone(recovery.restore_until)
        self.gui.Dialog.assert_not_called()

    def test_startup_on_arctic_does_not_repeat_old_recovery_when_switching_later(self):
        old_log = self.skin / 'kodi.old.log'
        old_log.write_text("23:34:36 error: failed to load requested skin 'skin.arctic.fuse.3'\n", encoding='utf-8')
        recovery = self.updates.SkinRecovery()
        recovery.tick()
        self.start_in_estuary()
        recovery.tick()
        self.assertIsNone(recovery.restore_until)
        self.gui.Dialog.assert_not_called()

    def test_upstream_skin_upgrade_is_pending(self):
        self.mark_current()
        self.versions['skin.arctic.fuse.3'] = '3.6.0'
        self.assertTrue(self.updater.pending())

    def test_provider_left_on_previous_release_is_repaired(self):
        self.mark_current()
        self.versions[self.m.PROVIDER] = '0.9.13'
        self.assertTrue(self.updater.pending())

    def test_active_video_is_deferred_even_when_user_is_idle(self):
        self.players = [{'playerid': 1, 'type': 'video'}]
        self.assertFalse(self.updater.ready())

    def test_music_is_deferred(self):
        self.players = [{'playerid': 0, 'type': 'audio'}]
        self.assertFalse(self.updater.ready())

    def test_open_dialog_is_deferred(self):
        self.dialog = 10100
        self.assertFalse(self.updater.ready())

    def test_user_navigation_is_deferred(self):
        self.idle = 14
        self.assertFalse(self.updater.ready())

    def test_movie_card_is_deferred(self):
        self.properties['Family.Card.Active'] = 'true'
        self.assertFalse(self.updater.ready())

    def test_another_install_is_deferred(self):
        self.properties['Family.Setup.InProgress'] = 'manual'
        self.assertFalse(self.updater.ready())

    def test_selected_other_skin_is_respected(self):
        self.skin_id = 'skin.estuary'
        self.assertFalse(self.updater.ready())

    def test_successful_update_commits_once_and_restarts_service(self):
        backup = Mock()
        self.assertTrue(self.updater.apply(backup))
        self.m.apply.assert_called_once_with(backup, restart_service=False)
        self.assertEqual(self.read(self.updater.state_path)['status'], 'applied')
        self.assertFalse(self.updates.Updater().pending())
        self.xbmc.executebuiltin.assert_called_with(
            'RunScript(special://home/addons/script.michal.family.repair/service.py)')
        self.assertFalse(self.properties.get('Family.Setup.InProgress'))

    def test_runtime_repair_upgrades_provider_without_rebuilding_existing_skin(self):
        self.write(self.bundle / 'resources/update-policy.json',
                   {'version': self.m.VERSION, 'runtime_from': [self.original_changes['version'], self.m.VERSION]})
        self.versions['skin.arctic.fuse.3'] = '3.5.10'
        self.m.apply.side_effect = RuntimeError('Layout rebuild cannot finish')
        self.m.install_provider = Mock(
            side_effect=lambda: self.versions.update({self.m.PROVIDER: '0.9.14'}))
        self.assertTrue(self.updater.apply(Mock()))
        self.m.apply.assert_not_called()
        self.m.install_provider.assert_called_once_with()
        self.assertTrue(self.updater.target['runtime_only'])
        self.assertEqual(self.read(self.changes_path)['provider_sha256'], 'new-checksum')
        self.assertEqual(self.read(self.changes_path)['skin_version'], '3.5.4')
        self.assertFalse(self.updates.Updater().pending())

    def test_runtime_repair_restores_provider_when_install_fails(self):
        self.write(self.bundle / 'resources/update-policy.json',
                   {'version': self.m.VERSION, 'runtime_from': [self.original_changes['version']]})
        def interrupted_install():
            (self.provider / 'core.py').write_text('incomplete update')
            (self.provider / 'new_module.py').write_text('new file')
            raise OSError('Install interrupted')
        self.m.install_provider = Mock(side_effect=interrupted_install)
        self.assertFalse(self.updater.apply(Mock()))
        self.assertEqual((self.provider / 'core.py').read_text(), 'previous working source')
        self.assertFalse((self.provider / 'new_module.py').exists())
        self.assertEqual(self.read(self.changes_path), self.original_changes)
        failure = self.read(self.updater.state_path)
        self.assertTrue(failure['restored'])
        self.assertEqual(failure['stage'], 'update_provider')
        self.assertEqual(self.m.record_failure.call_args.args[2], 'update_provider')

    def test_partial_failure_restores_previous_files_and_manifest(self):
        def broken(*args, **kwargs):
            (self.provider / 'core.py').write_text('incomplete update')
            (self.provider / 'new_module.py').write_text('new file')
            (self.skin / '1080i/Includes_Home.xml').write_text('<incomplete/>')
            self.setting_values['locale.audiolanguage'] = 'English'
            self.write(self.changes_path, {'version': 'unfinished'})
            raise RuntimeError('Interrupted layout generation')
        self.m.apply.side_effect = broken
        self.assertFalse(self.updater.apply(Mock()))
        self.assertEqual((self.provider / 'core.py').read_text(), 'previous working source')
        self.assertFalse((self.provider / 'new_module.py').exists())
        self.assertEqual((self.skin / '1080i/Includes_Home.xml').read_text(), '<previous/>')
        self.assertEqual(self.read(self.changes_path), self.original_changes)
        self.assertEqual(self.setting_values['locale.audiolanguage'], 'Czech')
        state = self.read(self.updater.state_path)
        self.assertEqual(state['status'], 'error')
        self.assertTrue(state['restored'])
        self.assertFalse(self.updates.Updater().ready())
        self.assertFalse(self.properties.get('Family.Setup.InProgress'))

    def test_failure_before_backup_keeps_previous_state(self):
        with patch.object(self.updates.Snapshot, 'capture', side_effect=OSError('disk unavailable')):
            self.assertFalse(self.updater.apply(Mock()))
        self.m.apply.assert_not_called()
        self.assertEqual(self.read(self.changes_path), self.original_changes)
        self.assertFalse(self.properties.get('Family.Setup.InProgress'))

    def test_snapshot_and_restore_work_when_shared_storage_denies_metadata(self):
        import errno
        with patch('shutil.copystat', side_effect=PermissionError(errno.EACCES, 'Permission denied')) as metadata:
            snapshot = self.updates.Snapshot()
            snapshot.capture()
            (self.provider / 'core.py').write_text('changed source')
            snapshot.restore()
        self.assertEqual((self.provider / 'core.py').read_text(), 'previous working source')
        metadata.assert_not_called()


if __name__ == '__main__':
    unittest.main()
