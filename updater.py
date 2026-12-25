"""Small, manual GitHub release checker used by the desktop application."""
import json
import re
from urllib.request import Request, urlopen

from app_version import RELEASES_URL, RELEASE_URL, VERSION


def version_key(value):
    match = re.match(r'^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?', str(value).strip())
    return tuple(int(match.group(i) or 0) for i in range(1, 4)) if match else (0, 0, 0)


def check(timeout=12):
    request = Request(RELEASES_URL, headers={
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'Qianyu/%s' % VERSION,
    })
    with urlopen(request, timeout=timeout) as response:
        releases = json.loads(response.read().decode('utf-8'))
    candidates = [item for item in releases if isinstance(item, dict) and
                  not item.get('draft') and isinstance(item.get('tag_name'), str)]
    if not candidates:
        raise ValueError('没有找到可用版本')
    latest = max(candidates, key=lambda item: version_key(item['tag_name']))
    tag = latest['tag_name']
    return dict(current=VERSION, latest=tag.lstrip('v'), newer=version_key(tag) > version_key(VERSION),
                url=latest.get('html_url') or RELEASE_URL,
                name=latest.get('name') or tag,
                prerelease=bool(latest.get('prerelease')))
