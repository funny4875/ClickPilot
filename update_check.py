"""Non-blocking release discovery; the application opens only the official releases page."""
import json
import re
from urllib.request import Request, urlopen

API_URL = 'https://api.github.com/repos/funny4875/ClickPilot/releases/latest'
RELEASES_URL = 'https://github.com/funny4875/ClickPilot/releases/latest'

def version_tuple(value):
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else None

def latest_update(current):
    try:
        request = Request(API_URL, headers={'User-Agent': 'ClickPilot', 'Accept': 'application/vnd.github+json'})
        with urlopen(request, timeout=5) as response:
            payload = json.load(response)
        latest = payload.get('tag_name')
        new_version, old_version = version_tuple(latest), version_tuple(current)
        return latest if new_version and old_version and new_version > old_version else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None
