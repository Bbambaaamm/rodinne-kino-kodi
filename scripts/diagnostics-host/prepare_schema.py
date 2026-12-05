"""Generate the server's validation schema from the Kodi client's allowlist."""
import json
from pathlib import Path
import runpy


ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / 'addons/plugin.video.webshare.available/diagnostic_events.py'


def main():
    source = runpy.run_path(str(CLIENT))
    mapping = {'event': 'EVENTS', 'stage': 'STAGES', 'error': 'ERRORS', 'platform': 'PLATFORMS'}
    schema = {field: sorted(source[name]) for field, name in mapping.items()}
    print(json.dumps(schema, separators=(',', ':'), sort_keys=True))


if __name__ == '__main__':
    main()
