"""Publish an aggregate from the HTTPS collector using the private repo's CI token."""
import base64
import datetime as dt
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    repo = os.environ['GITHUB_REPOSITORY']
    if repo.lower() != 'bbambaaamm/rodinne-kino-diagnostics':
        raise RuntimeError('Unexpected destination repository')
    url = os.environ['KODI_REPORT_URL']
    target = urlsplit(url)
    if target.scheme != 'https' or not target.hostname or target.username or target.password or target.query or target.fragment:
        raise ValueError('Invalid report URL')
    token = os.environ['KODI_REPORT_KEY']
    if len(token) < 32:
        raise ValueError('Missing report token')
    today = dt.datetime.now(dt.timezone.utc).date()
    sample = os.environ.get('KODI_SAMPLE') == 'true'
    monday = today - dt.timedelta(days=today.weekday() + (0 if sample else 7))
    client = build_opener(NoRedirect())
    report_url = f'{url}?week={monday}' + ('&sample=1' if sample else '')
    with client.open(Request(report_url, headers={'Authorization': 'Bearer ' + token}), timeout=20) as response:
        summary = response.read(400_001)
    if len(summary) > 400_000 or not summary.startswith('# Technické události Rodinného kina'.encode()):
        raise ValueError('Unexpected report format')
    if sample:
        summary = '# Testovací souhrn HTTPS příjmu\n\nTento soubor obsahuje simulované události.\n\n'.encode() + summary
    payload = {'message': 'Diagnostika za týden od ' + monday.isoformat(),
               'content': base64.b64encode(summary).decode('ascii')}
    base = 'https://api.github.com/repos/' + repo
    headers = {'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN'],
               'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json',
               'User-Agent': 'RodinneKinoDiagnostics'}
    with client.open(Request(base, headers=headers), timeout=20) as response:
        if json.load(response).get('private') is not True:
            raise RuntimeError('Diagnostic summaries require a private repository')
    folder = 'overeni' if sample else 'souhrny'
    filename = ('https-' if sample else '') + f'{monday}.md'
    destination = base + f'/contents/{folder}/{filename}'
    try:
        with client.open(Request(destination, headers=headers), timeout=20) as response:
            previous = json.load(response)
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        if previous.get('encoding') == 'base64' and ''.join(previous['content'].split()) == payload['content']:
            return
        payload['sha'] = previous['sha']
    with client.open(Request(destination, headers=headers, data=json.dumps(payload).encode('utf-8'),
                             method='PUT'), timeout=20) as response:
        print(f'{folder}/{filename} ({response.status})')


if __name__ == '__main__':
    main()
