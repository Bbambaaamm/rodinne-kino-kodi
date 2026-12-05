import datetime as dt
from contextlib import closing, nullcontext
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
PROVIDER = ROOT / 'addons/plugin.video.webshare.available'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recovery = load('stream_recovery', PROVIDER / 'stream_recovery.py')
collector = load('diagnostics_collector', ROOT / 'scripts/diagnostics_collector.py')
windows_hevc = load('windows_hevc', PROVIDER / 'windows_hevc.py')


class SoftwareHEVCTests(unittest.TestCase):
    def test_scoped_windows_setting_is_restored_after_playback(self):
        state = {'dxva': True}

        def rpc(method, args=None):
            if method == 'Player.GetActivePlayers':
                return []
            if method == 'Settings.GetSettingValue':
                return {'value': state['dxva']}
            self.assertEqual(args['setting'], windows_hevc.SETTING)
            state['dxva'] = args['value']
            return True

        with tempfile.TemporaryDirectory() as path:
            worker = windows_hevc.SoftwareHEVC(path, rpc)
            worker.prepare()
            self.assertFalse(state['dxva'])
            with patch.object(windows_hevc.time, 'monotonic', side_effect=[1, 2, 3, 5]):
                worker.tick(active=True, transitioning=False)
                worker.tick(active=False, transitioning=True)
                worker.tick(active=False, transitioning=False)
                self.assertFalse(state['dxva'])
                worker.tick(active=False, transitioning=False)
            self.assertTrue(state['dxva'])
            self.assertFalse(worker.path.exists())

    def test_no_override_if_playback_is_active_or_software_is_already_selected(self):
        with tempfile.TemporaryDirectory() as path:
            rpc = Mock(side_effect=[[{'playerid': 1}], [], {'value': False}])
            worker = windows_hevc.SoftwareHEVC(path, rpc)
            worker.prepare()
            worker.prepare()
            self.assertFalse(worker.path.exists())
            self.assertEqual(rpc.call_count, 3)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.log = Path(scratch.name) / 'kodi.log'
        self.log.write_bytes(b'old session\n')
        self.link = Mock(return_value='https://fresh.invalid')
        self.open = Mock(return_value='replacement')
        self.report = Mock()
        self.retry = recovery.Recovery(self.log, self.link, self.open, self.report, Mock())
        self.context = {'canonical': 'original', 'retry_candidate': {'ident': 'fixture'},
                        'log_boundary': recovery.log_boundary(self.log)}
        self.now = time.time()
        self.append('CVideoPlayer::OpenFile: http://private.invalid/video')

    def append(self, text, at=None):
        stamp = dt.datetime.fromtimestamp(self.now if at is None else at).isoformat(sep=' ', timespec='milliseconds')
        with self.log.open('ab') as stream:
            stream.write((stamp + ' T:870 error <general>: ' + text + '\n').encode())

    def fail(self, paused=False, cancelled=False):
        return self.retry.on_stop(self.context, 117, 200, self.now, paused, cancelled)

    def test_timeout_refreshes_same_source_and_position_once(self):
        self.append('CCurlFile::CReadState::FillBuffer - (0xad01) Failed: Timeout was reached(28)')
        self.assertTrue(self.fail())
        self.retry.future.result(timeout=2)
        self.assertIsNone(self.retry.poll(False, 'original', False))
        self.link.assert_called_once_with({'ident': 'fixture'})
        self.open.assert_called_once_with(self.context, 'https://fresh.invalid', 117)
        self.assertEqual(self.retry.poll(True, 'replacement', False, target_started=True), 'reopened')
        self.retry.finish('reopened')
        self.context['retried'] = True
        self.assertTrue(self.fail())
        self.link.assert_called_once()
        self.report.assert_called_with('stream_timeout_after_retry')

    def test_normal_stop_cancellation_and_paused_video_do_not_restart(self):
        self.append('CVideoPlayer::CloseFile()')
        self.assertFalse(self.fail())
        self.append('CCurlFile::FillBuffer - Failed: Timeout was reached(28)')
        self.assertFalse(self.fail(cancelled=True))
        self.assertFalse(self.fail(paused=True))
        self.link.assert_not_called()

    def test_recovered_read_and_other_player_are_ignored(self):
        self.append('CCurlFile::FillBuffer - Failed: Timeout was reached(28)', at=self.now - 4)
        self.assertFalse(self.fail())
        self.append('CCurlFile::FillBuffer - Failed: Timeout was reached(28)')
        self.append('CVideoPlayer::OpenFile: unrelated')
        self.assertFalse(self.fail())
        self.link.assert_not_called()

    def test_link_failure_and_new_playback_do_not_start_a_player(self):
        self.link.side_effect = TimeoutError()
        self.append('CCurlFile::FillBuffer - Failed: Timeout was reached(28)')
        self.assertTrue(self.fail())
        with self.assertRaises(TimeoutError):
            self.retry.future.result(timeout=2)
        self.assertEqual(self.retry.poll(False, 'original', False), 'retry_link_failed')
        self.assertEqual(self.retry.poll(True, 'different', False), 'cancelled')
        self.open.assert_not_called()

    def test_native_receive_error_correlates_with_timeout_on_the_same_read(self):
        stalled_at = self.now - 22
        # Give the fixture a playback boundary before the two native events.
        self.context['log_boundary'][2] = stalled_at - 10
        self.log.write_bytes(b'old session\n')
        self.append('CCurlFile::CReadState::FillBuffer - (0xad01) Failed: Timeout was reached(28)', at=stalled_at)
        self.append('CCurlFile::CReadState::FillBuffer - (0xbe02) Failed: Receiving data(56)')
        self.assertFalse(recovery.confirmed_timeout(self.log, self.context['log_boundary'],
                                                    self.now, stalled_at))
        self.append('CCurlFile::CReadState::FillBuffer - (0xad01) Failed: Receiving data(56)')
        self.assertTrue(recovery.confirmed_timeout(self.log, self.context['log_boundary'],
                                                   self.now, stalled_at))
        self.assertFalse(recovery.confirmed_timeout(self.log, self.context['log_boundary'],
                                                    self.now, self.now - 3))


class CollectorTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'events.db'
        self.event = {'event': 'stream_timeout', 'id': uuid4().hex, 'stage': 'playback',
                      'error': 'none', 'kodi': '21.2', 'addon': '1.8.29',
                      'provider': '0.9.27', 'platform': 'android'}

    def request(self, row):
        content = json.dumps([row]).encode()
        respond = Mock()
        collector.application(self.path)({
            'PATH_INFO': '/events', 'REQUEST_METHOD': 'POST',
            'CONTENT_TYPE': 'application/json', 'CONTENT_LENGTH': str(len(content)),
            'wsgi.input': io.BytesIO(content),
        }, respond)
        return respond.call_args.args[0]

    def test_collector_deduplicates_and_rejects_names_links_and_credentials(self):
        self.assertEqual(self.request(self.event), '204 No Content')
        self.assertEqual(self.request(self.event), '204 No Content')
        for field in ('url', 'title', 'tmdb_id', 'token', 'username', 'ip'):
            self.assertEqual(self.request(dict(self.event, **{field: 'secret'})), '400 Bad Request')
        self.assertEqual(self.request(dict(self.event, addon='1.8.29-private')), '400 Bad Request')
        with closing(collector.connect(self.path)) as db:
            today = collector.utc_date()
            summary = collector.report(db, today - dt.timedelta(days=today.weekday()))
        self.assertIn('Celkem 1 událostí', summary)
        self.assertIn('stream_timeout', summary)
        self.assertNotIn(self.event['id'], summary)

    def test_never_writes_to_a_public_repository(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"private":false}')
        with patch.object(collector, 'build_opener', return_value=opener):
            with self.assertRaisesRegex(RuntimeError, 'private GitHub'):
                collector.publish('owner/repo', 'test-token', dt.date(2026, 11, 30), 'test summary')
        opener.open.assert_called_once()

    def test_summary_has_one_deterministic_private_path(self):
        opener = Mock()
        missing = HTTPError('', 404, '', None, None)
        answers = iter([io.BytesIO(b'{"private":true}'), missing, io.BytesIO(b'{}')])

        def request(*_args, **_kwargs):
            result = next(answers)
            if isinstance(result, HTTPError):
                raise result
            return result

        opener.open.side_effect = request
        with patch.object(collector, 'build_opener', return_value=opener):
            collector.publish('owner/repo', 'test-token', dt.date(2026, 11, 30), 'test summary')
        sent = opener.open.call_args.args[0]
        self.assertEqual(sent.get_method(), 'PUT')
        self.assertTrue(sent.full_url.endswith('/contents/souhrny/2026-11-30.md'))


class DiagnosticClientTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        kodi = SimpleNamespace(log=Mock(), LOGINFO=1,
                               getCondVisibility=lambda name: name.lower().endswith('android'),
                               getInfoLabel=lambda _: '21.2 (example)')
        self.addon = SimpleNamespace(getSettingBool=Mock(return_value=False),
                                     getAddonInfo=lambda key: scratch.name if key == 'profile' else '1.8.29')
        with patch.dict(sys.modules, {'xbmc': kodi, 'xbmcaddon': SimpleNamespace(Addon=lambda _: self.addon),
                                      'xbmcvfs': SimpleNamespace(translatePath=lambda path: path)}):
            self.client = load('family_diagnostics', PROVIDER / 'family_diagnostics.py')

    def queued(self):
        with closing(self.client.connect()) as db:
            return db.execute('SELECT COUNT(*) FROM pending').fetchone()[0]

    def test_sharing_is_enabled_by_default(self):
        settings = ET.parse(PROVIDER / 'resources/settings.xml')
        sharing = settings.find(f'.//setting[@id="{self.client.CONSENT}"]')
        self.assertIsNotNone(sharing)
        self.assertEqual(sharing.get('default'), 'true')

    def test_opt_in_and_opt_out(self):
        self.client.record('stream_timeout')
        self.assertEqual(self.queued(), 0)
        self.addon.getSettingBool.return_value = True
        self.client.record('stream_timeout', 'private URL', 'raw token')
        self.assertEqual(self.queued(), 1)
        self.addon.getSettingBool.return_value = False
        upload = self.client.Upload()
        upload.endpoint = 'https://example.invalid/events'
        with patch.object(self.client, 'build_opener') as opener:
            upload.upload()
            opener.assert_not_called()
        self.assertEqual(self.queued(), 0)

    def test_offline_delivery_and_https_only(self):
        self.addon.getSettingBool.return_value = True
        self.client.record('stream_timeout')
        upload = self.client.Upload()
        upload.endpoint = 'http://example.invalid/events'
        with patch.object(self.client, 'build_opener') as opener:
            upload.upload()
            opener.assert_not_called()
            upload.endpoint = 'https://example.invalid/events'
            opener.return_value.open.side_effect = TimeoutError()
            upload.upload()
            self.assertEqual(self.queued(), 1)
            response = Mock(status=204)
            opener.return_value.open.side_effect = None
            opener.return_value.open.return_value = nullcontext(response)
            upload.upload()
            payload = json.loads(opener.return_value.open.call_args.args[0].data)
        self.assertEqual(self.queued(), 0)
        self.assertEqual(payload[0]['event'], 'stream_timeout')
        self.assertEqual(payload[0]['platform'], 'android')
