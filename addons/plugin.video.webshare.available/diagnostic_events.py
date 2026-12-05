"""Fields shared by Kodi and the collector. No free text or viewing identifiers."""
import re


EVENTS = frozenset({
    'stream_timeout', 'stream_timeout_after_retry', 'retry_link_timeout',
    'retry_link_failed', 'retry_start_timeout', 'retry_start_failed',
    'retry_restored', 'retry_seek_failed', 'retry_cancelled',
    'setup_failure', 'service_failure', 'source_failure',
})
STAGES = frozenset({
    'playback', 'source', 'install', 'setup_preview', 'layout', 'service',
    'provider', 'accounts', 'skin', 'update', 'other',
})
ERRORS = frozenset({
    'none', 'other', 'PermissionError', 'ModuleNotFoundError', 'RuntimeError',
    'TimeoutError', 'HTTPError', 'URLError', 'FileNotFoundError', 'OSError',
    'ValueError', 'TypeError', 'ParseError', 'ConnectionError',
})
PLATFORMS = frozenset({'android', 'windows', 'linux', 'osx', 'ios', 'other'})
FIELDS = frozenset({'id', 'event', 'stage', 'error', 'kodi', 'addon', 'provider', 'platform'})


def version(value):
    match = re.match(r'^\d{1,3}(?:\.\d{1,3}){0,3}(?![.\d])', str(value)[:64])
    return match.group() if match else '0'


def valid(row):
    return (
        isinstance(row, dict) and row.keys() == FIELDS
        and all(isinstance(value, str) and len(value) <= 32 for value in row.values())
        and re.fullmatch(r'[a-f0-9]{32}', row['id']) is not None
        and row['event'] in EVENTS and row['stage'] in STAGES
        and row['error'] in ERRORS and row['platform'] in PLATFORMS
        and all(row[name] == version(row[name]) for name in ('kodi', 'addon', 'provider'))
    )
