"""Installer diagnostics and recovery of old carousel bindings."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
MAINTENANCE = ROOT / 'addons/script.michal.family.repair/maintenance.py'


class SetupDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.properties = {}
        self.log = Mock()
        self.rebuild = Mock()
        home = SimpleNamespace(
            setProperty=self.properties.__setitem__,
            getProperty=lambda key: self.properties.get(key, ''),
            clearProperty=lambda key: self.properties.pop(key, None),
        )
        spec = importlib.util.spec_from_file_location(
            'diagnostics_paging', ROOT / 'addons/plugin.video.webshare.available/paging.py')
        paging = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(paging)
        env = dict(HOME=home, VERSION='1.8.24', PROFILE=str(self.root / 'profile'),
                   PATH=str(self.root / 'install'), USER=str(self.root / 'user'),
                   json=json, os=os, re=re, shutil=shutil, time=time,
                   traceback=traceback, tempfile=tempfile,
                   xbmc=SimpleNamespace(log=self.log, LOGERROR=4),
                   provider_module=lambda _: paging, rebuild_layout=self.rebuild)
        names = {'status', 'record_failure', 'failure_text', 'read_json', 'write_json', 'paging_patch'}
        tree = ast.parse(MAINTENANCE.read_text(encoding='utf-8'))
        nodes = [node for node in tree.body if
                 isinstance(node, ast.FunctionDef) and node.name in names
                 or isinstance(node, ast.Assign) and any(
                     isinstance(target, ast.Name) and target.id == 'FAILURE_STEPS'
                     for target in node.targets)]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAINTENANCE), 'exec'), env)
        self.env = env

    def test_setup_error_gives_failed_step_without_exporting_message_or_path(self):
        self.env['status']('layout')
        try:
            raise OSError('private https://account.invalid/token=confidential')
        except OSError as error:
            detail = self.env['record_failure']('setup', error)
        rendered = self.env['failure_text'](detail)
        self.assertIn('Vytvoření nabídek', rendered)
        self.assertIn('OSError', rendered)
        self.assertIn('test_setup_diagnostics.py:', rendered)
        saved = self.root / 'profile/last-error.json'
        self.assertEqual(detail, json.loads(saved.read_text()))
        for value in (rendered, saved.read_text(), str(self.log.call_args)):
            self.assertNotIn('confidential', value)
            self.assertNotIn(str(self.root), value)

    def test_missing_widget_limit_is_repaired_and_interrupted_rebuild_retried(self):
        write = self.env['write_json']
        write(str(self.root / 'install/resources/layout.json'), {'nodes': {'1101widgets': []}})
        path = (self.root / 'user/addon_data/script.skinvariables/nodes/skin.arctic.fuse.3'
                / 'skinvariables-shortcut-1101widgets.json')
        trend = {'guid': 'webshare-movie-trending',
                 'path': 'plugin://plugin.video.webshare.available/?action=list&kind=movie&source=trending'}
        other = {'path': 'plugin://another.addon/', 'widget_limit': '12'}
        write(str(path), [trend, other])
        self.rebuild.side_effect = [RuntimeError('Template interrupted'), None]
        with self.assertRaises(RuntimeError):
            self.env['paging_patch']()
        repaired, unaffected = json.loads(path.read_text())
        self.assertEqual(unaffected, other)
        self.assertEqual(repaired['widget_limit'], '0')
        self.assertIn('Family.Paging.Count.list_movie_trending', repaired['path'])
        self.assertTrue(self.env['paging_patch']())
        self.assertFalse(self.env['paging_patch']())
        self.assertEqual(self.rebuild.call_count, 2)


if __name__ == '__main__':
    unittest.main()
