"""Small, manual GitHub release checker used by the desktop application."""
import json
import re
import sys
from urllib.request import Request, urlopen

from app_version import RELEASES_URL, RELEASE_URL, VERSION


def version_key(value):
    match = re.fullmatch(r'v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})', str(value))
    return tuple(map(int, match.groups())) if match else (0, 0, 0)


def check(timeout=12, package=None):
    if package is None:
        package = 'windows' if sys.platform == 'win32' else (
            'amd64' if getattr(sys, 'frozen', False) else 'all')
    request = Request(RELEASES_URL, headers={'Accept': 'application/vnd.github+json',
                                            'User-Agent': 'Qianyu'})
    with urlopen(request, timeout=timeout) as response:
        data = response.read(4000001)
    if len(data) > 4000000:
        raise ValueError('发布列表过大')
    best = (0, 0, 0)
    result = None
    for item in json.loads(data):
        if not isinstance(item, dict) or item.get('draft'):
            continue
        tag = item.get('tag_name', '')
        key = version_key(tag)
        if key <= best:
            continue
        version = tag.lstrip('v')
        file = ('Qianyu-%s-windows-x64.exe' % version if package == 'windows'
                else 'qianyu_%s_%s.deb' % (version, package))
        if not any(a.get('name') == file and a.get('state') == 'uploaded'
                   for a in item.get('assets', [])):
            continue
        best = key
        result = dict(latest=version, newer=key > version_key(VERSION),
                      url=RELEASE_URL+'/tag/'+tag, prerelease=bool(item.get('prerelease')),
                      download=RELEASE_URL+'/download/'+tag+'/'+file, file=file)
    if not result:
        raise ValueError('未找到适用的桌面安装包')
    return result
