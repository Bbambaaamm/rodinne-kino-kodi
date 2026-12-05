"""Regression coverage for the Trakt handoff at Kodi's resolver boundary."""
import ast
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


SOURCE = Path(__file__).resolve().parents[1] / 'addons/plugin.video.webshare.available'


class Window:
    def __init__(self):
        self.properties = {}

    def getProperty(self, name):
        return self.properties.get(name, '')

    def setProperty(self, name, value):
        self.properties[name] = value

    def clearProperty(self, name):
        self.properties.pop(name, None)


class PlaybackTraktIdentityTests(unittest.TestCase):
    def setUp(self):
        self.home = Window()
        self.resolve = Mock()
        self.item = Mock()
        self.tag = self.item.getVideoInfoTag.return_value
        self.tag.getMediaType.return_value = 'movie'
        self.tag.getTitle.return_value = ''
        env = {
            'HOME': self.home, 'json': json, 'os': os, 'HANDLE': 42,
            'xbmcplugin': SimpleNamespace(setResolvedUrl=self.resolve),
            'xbmcgui': SimpleNamespace(ListItem=Mock(return_value=self.item)),
            'core': SimpleNamespace(artwork=lambda _meta: {}),
            'PARAMS': {},
            'time': SimpleNamespace(time=lambda: 100, monotonic=lambda: 50),
        }
        for file, names in (
            ('tracking.py', {'TRAKT_IDS', 'FAMILY_TRAKT_IDS', 'LEGACY_TRAKT_IDS',
                             'clear_trakt_ids', 'publish_trakt_ids', 'ResumePlayer', 'write_json', 'read_json'}),
            ('family.py', {'record_title', 'metadata_item', 'deliver_resolved', 'prepare_hevc'}),
        ):
            path = SOURCE / file
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            selected = [node for node in tree.body if (
                isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names
                or isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id in names for target in node.targets))]
            exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), env)
        self.env = env
        self.deliver = env['deliver_resolved']
        self.clear_ids = env['clear_trakt_ids']
        self.metadata_item = env['metadata_item'] = Mock(wraps=env['metadata_item'])

    def delivery(self, kind, ident):
        item = {'kind': kind, 'tmdb_id': ident}
        meta = {}
        if kind == 'episode':
            item.update(season=3, episode=7)
            meta.update(episode_tmdb_id=7587574, show_title='Prsteny moci', title='Orodruina')
        self.deliver({'record': {'item': item, 'meta': meta},
                      'link': 'https://example.invalid/video'})

    def test_each_movie_id_is_available_when_kodi_starts_the_stream(self):
        handed_to_trakt = []
        self.resolve.side_effect = lambda *_: handed_to_trakt.append(
            json.loads(self.home.getProperty('script.trakt.ids')))
        self.delivery('movie', 1830)
        self.delivery('movie', 550)
        self.assertEqual(handed_to_trakt, [{'tmdb': 1830}, {'tmdb': 550}])

    def test_episode_supplies_its_show_id_at_start_and_keeps_its_episode_tag(self):
        self.delivery('movie', 1830)

        def check_handoff(*_):
            ids = json.loads(self.home.getProperty('script.trakt.ids'))
            record = self.metadata_item.call_args.args[0]
            self.assertEqual(ids, {'tmdb': 84773})
            self.assertEqual(record['meta']['episode_tmdb_id'], 7587574)
            self.assertEqual((record['item']['season'], record['item']['episode']), (3, 7))
            self.tag.setMediaType.assert_called_with('episode')
            self.tag.setTvShowTitle.assert_called_with('Prsteny moci')
            self.tag.setSeason.assert_called_with(3)
            self.tag.setEpisode.assert_called_with(7)
            self.item.setUniqueIDs.assert_called_with(
                {'tmdb': '7587574', 'tvshow.tmdb': '84773'}, 'tmdb')

        self.resolve.side_effect = check_handoff
        self.delivery('episode', 84773)
        self.resolve.side_effect = None
        self.delivery('movie', 550)
        self.assertEqual(json.loads(self.home.getProperty('script.trakt.ids')), {'tmdb': 550})

    def test_cleanup_leaves_another_addons_ids_alone(self):
        self.delivery('episode', 84773)
        other_ids = json.dumps({'imdb': 'tt0068098'})
        self.home.setProperty('script.trakt.ids', other_ids)
        self.clear_ids()
        self.assertEqual(self.home.getProperty('script.trakt.ids'), other_ids)
        self.assertEqual(self.home.getProperty('Family.Trakt.OwnedIds'), '')

    def test_cleans_up_a_movie_hint_left_by_old_versions(self):
        previous_ids = json.dumps({'tmdb': 1830})
        self.home.setProperty('Family.Trakt.MovieIds', previous_ids)
        self.home.setProperty('script.trakt.ids', previous_ids)
        self.clear_ids()
        self.assertEqual(self.home.getProperty('script.trakt.ids'), '')
        self.assertEqual(self.home.getProperty('Family.Trakt.MovieIds'), '')

    def test_completed_episode_preserves_the_identity_that_refreshes_kodi_lists(self):
        with TemporaryDirectory() as profile:
            self.env['PROFILE'] = profile
            tracker = self.env['ResumePlayer']()
            tracker.context = {'record': {'item': {'kind': 'episode', 'tmdb_id': 84773,
                                                   'season': 3, 'episode': 7}}}
            tracker.position, tracker.duration = 4067, 4068
            tracker.commit(False)
            key = 'episode:84773:3:7'
            saved = json.loads((Path(profile) / 'family-progress.json').read_text())
            event = json.loads(self.home.getProperty('Family.LastPlayback'))
            self.assertTrue(saved[key]['completed'])
            self.assertTrue(event['completed'])
            self.assertEqual(event['identity'], key)
            revision = self.home.getProperty('Family.Paging.Revision')
            self.assertEqual(event['revision'], revision)
            self.assertEqual(self.home.getProperty('Family.Paging.ChangedShow'), '84773:' + revision)

    def test_failed_resolve_removes_the_handoff_for_both_media_types(self):
        self.resolve.side_effect = RuntimeError('Kodi rejected the result')
        for kind, ident in (('movie', 1830), ('episode', 84773)):
            with self.subTest(kind=kind):
                with self.assertRaises(RuntimeError):
                    self.delivery(kind, ident)
                self.assertEqual(self.home.getProperty('script.trakt.ids'), '')
                self.assertEqual(self.home.getProperty('Family.ManagedStartAt'), '')
