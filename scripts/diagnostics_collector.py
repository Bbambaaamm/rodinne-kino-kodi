"""HTTPS intake behind a reverse proxy, and weekly summaries for private GitHub."""
import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from wsgiref.simple_server import make_server, WSGIRequestHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addons/plugin.video.webshare.available'))
from diagnostic_events import valid


MAX_BODY = 8192
MAX_DAILY = 5000
COLUMNS = ('event', 'stage', 'error', 'kodi', 'addon', 'provider', 'platform')


def connect(path):
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS events('
               'id TEXT PRIMARY KEY, day TEXT, event TEXT, stage TEXT, error TEXT, '
               'kodi TEXT, addon TEXT, provider TEXT, platform TEXT)')
    db.execute('CREATE INDEX IF NOT EXISTS events_day ON events(day)')
    return db


def utc_date():
    return dt.datetime.now(dt.timezone.utc).date()


def receive(db, rows, day):
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM events WHERE day < ?', ((day - dt.timedelta(days=30)).isoformat(),))
        existing = db.execute('SELECT COUNT(*) FROM events WHERE day = ?', (day.isoformat(),)).fetchone()[0]
        if existing + len(rows) > MAX_DAILY:
            return False
        db.executemany('INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?)',
                       [(row['id'], day.isoformat(), *(row[name] for name in COLUMNS)) for row in rows])
    return True


def application(database):
    def app(env, start_response):
        response = '400 Bad Request'
        if env['PATH_INFO'] != '/events' or env['REQUEST_METHOD'] != 'POST':
            response = '404 Not Found'
        elif env.get('CONTENT_TYPE', '').split(';', 1)[0] == 'application/json':
            try:
                size = int(env.get('CONTENT_LENGTH') or 0)
                if 0 < size <= MAX_BODY:
                    rows = json.loads(env['wsgi.input'].read(size))
                    if isinstance(rows, list) and 0 < len(rows) <= 20 and all(map(valid, rows)):
                        db = connect(database)
                        try:
                            response = ('204 No Content' if receive(db, rows, utc_date())
                                        else '429 Too Many Requests')
                        finally:
                            db.close()
            except (ValueError, RecursionError):
                pass
        start_response(response, [('Content-Length', '0'), ('Cache-Control', 'no-store')])
        return []
    return app


def report(db, monday):
    end = monday + dt.timedelta(days=7)
    rows = db.execute(
        'SELECT event, stage, error, kodi, addon, provider, platform, COUNT(*) FROM events '
        'WHERE day >= ? AND day < ? GROUP BY event, stage, error, kodi, addon, provider, platform '
        'ORDER BY COUNT(*) DESC, event, stage, error, kodi, addon, provider, platform',
        (monday.isoformat(), end.isoformat())).fetchall()
    total = sum(row[-1] for row in rows)
    lines = [f'# Technické události Rodinného kina · {monday} až {end - dt.timedelta(days=1)} UTC',
             '', f'Celkem {total} událostí z dobrovolně sdílené diagnostiky.', '',
             '| Událost | Krok | Chyba | Kodi | Instalátor | Filmový doplněk | Platforma | Počet |',
             '| --- | --- | --- | --- | --- | --- | --- | ---: |']
    lines.extend('| ' + ' | '.join(map(str, row)) + ' |' for row in rows)
    return '\n'.join(lines) + '\n'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def publish(repo, token, monday, summary, *, sample=False):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError('Invalid GitHub repository')
    base = 'https://api.github.com/repos/' + repo
    opener = build_opener(NoRedirect())

    def api(url, data=None):
        request = Request(url, None if data is None else json.dumps(data).encode('utf-8'), {
            'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
            'Content-Type': 'application/json', 'User-Agent': 'RodinneKinoDiagnostics',
        }, method='GET' if data is None else 'PUT')
        with opener.open(request, timeout=15) as result:
            return json.load(result)

    repository = api(base)
    if repository.get('private') is not True:
        raise RuntimeError('Diagnostic summaries require a private GitHub repository')
    folder = 'overeni' if sample else 'souhrny'
    target = base + '/contents/' + folder + '/' + monday.isoformat() + '.md'
    if sample:
        summary = '# Testovací souhrn\n\nTento soubor obsahuje simulované události.\n\n' + summary
    content = base64.b64encode(summary.encode('utf-8')).decode('ascii')
    payload = {'message': 'Diagnostika za týden od ' + monday.isoformat(), 'content': content}
    try:
        previous = api(target)
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        if previous.get('encoding') == 'base64' and ''.join(previous['content'].split()) == content:
            return
        payload['sha'] = previous['sha']
    api(target, payload)


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *_):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    subcommands = parser.add_subparsers(dest='command', required=True)
    serve = subcommands.add_parser('serve')
    serve.add_argument('--port', type=int, default=8784)
    for mode in ('report', 'publish'):
        subcommands.add_parser(mode).add_argument('--week', type=dt.date.fromisoformat)
    args = parser.parse_args()
    if args.command == 'serve':
        with make_server('127.0.0.1', args.port, application(args.db), handler_class=QuietHandler) as server:
            server.serve_forever()
        return
    today = utc_date()
    monday = args.week or today - dt.timedelta(days=today.weekday() + 7)
    if monday.weekday():
        parser.error('--week must be a Monday')
    db = connect(args.db)
    try:
        summary = report(db, monday)
    finally:
        db.close()
    if args.command == 'report':
        print(summary)
    else:
        publish(os.environ['DIAGNOSTICS_GITHUB_REPO'], os.environ['DIAGNOSTICS_GITHUB_TOKEN'], monday, summary)


if __name__ == '__main__':
    main()
