import csv
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time


COLORS = {"blue": "#3266bd", "green": "#138468", "orange": "#b86314",
          "purple": "#8251bc", "red": "#c34757", "grey": "#607483", "black": "#343e54"}
TYPES = {
    "文档": "txt md pdf doc docx odt rtf xls xlsx ods csv ppt pptx odp wps et dps ofd eml",
    "图片": "png jpg jpeg bmp gif webp tif tiff svg heic avif",
    "视频": "mp4 mov avi mkv webm m4v flv wmv",
    "音频": "wav ogg flac mp3 aac m4a wma",
    "压缩包": "zip rar tar gz xz bz2 7z tgz",
}
EXTENSIONS = {ext: kind for kind, names in TYPES.items() for ext in names.split()}


def data_dir():
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'Qianyu'
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "qianyu"


def scan(root, cancelled=lambda: False, progress=lambda count: None):
    entries = {}
    folders = [root]
    excluded = data_dir().resolve()
    errors = []
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(str(folder)) as listing:
                for item in listing:
                    if cancelled():
                        return None
                    if item.name.startswith((".", "~$")) or item.name == "$$TGL.DATA":
                        continue
                    try:
                        item.name.encode("utf8")
                        path = Path(item.path)
                        if os.name == 'nt':
                            attributes = item.stat(follow_symlinks=False).st_file_attributes
                            if attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM):
                                continue
                            if item.is_dir(follow_symlinks=False) and attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                                continue
                        if item.is_dir(follow_symlinks=False) and path != excluded:
                            folders.append(path)
                        elif item.is_file(follow_symlinks=False):
                            info = path.stat() if os.name == 'nt' else item.stat(follow_symlinks=False)
                            entries[path.relative_to(root).as_posix()] = (
                                str(info.st_dev), str(info.st_ino), info.st_size, info.st_mtime_ns)
                            if len(entries) % 500 == 0:
                                progress(len(entries))
                    except (OSError, UnicodeError) as error:
                        errors.append(str(error))
        except OSError as error:
            if folder == root:
                raise
            errors.append(str(error))
    if errors:
        raise OSError("有 %d 处无法读取，已保留原索引。\n%s" % (len(errors), errors[0]))
    return entries


def singletons(entries):
    result = {}
    for name, key in entries.items():
        result[key] = None if key in result else name
    return result


class Library:
    def __init__(self, folder):
        self.root = Path(folder).resolve()
        home = data_dir()
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = hashlib.sha256(os.fsencode(os.path.normcase(str(self.root)))).hexdigest()
        self.db = sqlite3.connect(str(home / (digest + ".sqlite3")))
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, dev TEXT, inode TEXT,
                size INTEGER, modified INTEGER, missing INTEGER DEFAULT 0,
                starred INTEGER DEFAULT 0, note TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
                category TEXT NOT NULL, color TEXT NOT NULL, aliases TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS links (
                file INTEGER REFERENCES files ON DELETE CASCADE,
                tag INTEGER REFERENCES tags ON DELETE CASCADE, PRIMARY KEY(file, tag));
            CREATE INDEX IF NOT EXISTS by_tag ON links(tag);
        """)

    def sync(self, entries):
        old = {row[0]: tuple(row[1:]) for row in self.db.execute(
            'SELECT path,dev,inode,size,modified FROM files')}
        before, after = singletons(old), singletons(entries)
        moves = []
        for key, name in after.items():
            prior = before.get(key)
            if prior and name and key[1] != '0' and prior not in entries and name not in old:
                moves.append((name, prior))
        with self.db:
            self.db.executemany('UPDATE files SET path=? WHERE path=?', moves)
            self.db.execute('UPDATE files SET missing=1 WHERE missing=0')
            self.db.executemany('''INSERT INTO files(path,dev,inode,size,modified) VALUES(?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET dev=excluded.dev,inode=excluded.inode,
                size=excluded.size,modified=excluded.modified,missing=0''',
                                ((name, *key) for name, key in entries.items()))
        return len(moves)

    def tags(self):
        return {row['id']: dict(row) for row in self.db.execute(
            'SELECT * FROM tags ORDER BY category COLLATE NOCASE,name COLLATE NOCASE')}

    def files(self):
        rows = {}
        for row in self.db.execute('SELECT * FROM files ORDER BY modified DESC,path'):
            path = Path(row['path'])
            rows[row['id']] = dict(row, tags=set(), name=path.name,
                                   kind=EXTENSIONS.get(path.suffix[1:].lower(), '其他'))
        for item, tag in self.db.execute('SELECT file,tag FROM links'):
            rows[item]['tags'].add(tag)
        return list(rows.values())

    def save_tag(self, name, category='', color='blue', aliases='', key=None):
        values = (name.strip(), category.strip(), color, aliases.strip())
        if not values[0] or len(values[0]) > 120 or color not in COLORS:
            raise ValueError('请输入 1 至 120 个字符的标签名，并选择颜色。')
        with self.db:
            if key is None:
                return self.db.execute('INSERT INTO tags(name,category,color,aliases) VALUES(?,?,?,?)',
                                       values).lastrowid
            self.db.execute('UPDATE tags SET name=?,category=?,color=?,aliases=? WHERE id=?',
                            (*values, key))
        return key

    def delete_tag(self, key):
        with self.db:
            self.db.execute('DELETE FROM tags WHERE id=?', (key,))

    def assign(self, ids, add=(), remove=()):
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO links VALUES(?,?)',
                                ((item, tag) for item in ids for tag in add))
            self.db.executemany('DELETE FROM links WHERE file=? AND tag=?',
                                ((item, tag) for item in ids for tag in remove))

    def star(self, ids, value):
        with self.db:
            self.db.executemany('UPDATE files SET starred=? WHERE id=?',
                                ((int(value), item) for item in ids))

    def note(self, item, text):
        with self.db:
            self.db.execute('UPDATE files SET note=? WHERE id=?', (text, item))

    def backup(self, filename):
        tags = self.tags()
        files = [{'path': row['path'], 'starred': row['starred'], 'note': row['note'],
                  'tags': [tags[key]['name'] for key in sorted(row['tags'])]} for row in self.files()
                 if row['tags'] or row['note'] or row['starred']]
        with open(filename, 'x', encoding='utf8') as output:
            json.dump({'format': 'qianyu-1', 'tags': list(tags.values()), 'files': files},
                      output, ensure_ascii=False, indent=2)

    def restore(self, filename):
        with open(filename, encoding='utf8') as source:
            data = json.load(source)
        if not isinstance(data, dict) or data.get('format') != 'qianyu-1':
            raise ValueError('不是签屿的备份。')
        return self.merge(data['tags'], data['files'])

    def merge(self, tags, files):
        matched = skipped = 0
        with self.db:
            for tag in tags:
                name, category, color, aliases = (tag[field] for field in ('name','category','color','aliases'))
                if (not all(isinstance(value, str) for value in (name, category, color, aliases))
                        or not name.strip() or len(name) > 120 or color not in COLORS):
                    raise ValueError('备份中有无效的标签。')
                self.db.execute('INSERT OR IGNORE INTO tags(name,category,color,aliases) VALUES(?,?,?,?)',
                                (name, category, color, aliases))
            for record in files:
                row = self.db.execute('SELECT id FROM files WHERE path=?', (record['path'],)).fetchone()
                if not row:
                    skipped += 1
                    continue
                if not isinstance(record['note'], str) or not isinstance(record['tags'], list):
                    raise ValueError('文件记录格式错误。')
                matched += 1
                self.db.execute('''UPDATE files SET starred=max(starred,?),
                    note=CASE WHEN note='' THEN ? ELSE note END WHERE id=?''',
                                (int(bool(record['starred'])), record['note'], row[0]))
                for name in record['tags']:
                    tag = self.db.execute('SELECT id FROM tags WHERE name=?', (name,)).fetchone()
                    if not tag:
                        raise ValueError('备份引用了未定义的标签。')
                    self.db.execute('INSERT OR IGNORE INTO links VALUES(?,?)', (row[0], tag[0]))
        return matched, skipped

    def import_taglyst(self):
        folder = self.root / '$$TGL.DATA'

        def metadata(field, default):
            path = folder / ('$$TGL.' + field + '.json')
            if not path.exists():
                return default
            if folder.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 16000000:
                raise ValueError('无法读取标签配置：' + field)
            with path.open(encoding='utf-8-sig') as source:
                return json.load(source)

        delimiter = metadata('taggingChar', '#')
        if not isinstance(delimiter, str) or len(delimiter) != 1:
            raise ValueError('仅支持单字符标签分隔符。')
        tags, lookup, files = {}, {}, []
        for key, definition in metadata('tagDB', {}).items():
            if key.startswith('_tagGroup:'):
                continue
            name = (definition.get('tagName') or key).strip()
            groups = definition.get('groupNameArray') or [definition.get('groupName') or '']
            aliases = definition.get('tagAliasNameArray') or []
            color = (definition.get('textClass') or '').split('-')[-1]
            tags[name] = dict(name=name, category=groups[0], aliases='，'.join(aliases),
                              color=color if color in COLORS else 'blue')
            for alternate in [key, *aliases]:
                lookup[alternate] = name
        for row in self.files():
            parts = [part.strip() for part in Path(row['name']).stem.split(delimiter)[1:]]
            if not parts or row['missing']:
                continue
            labels = []
            for part in parts:
                if not part or part.startswith('$'):
                    continue
                name = part if part in tags else lookup.get(part, part)
                tags.setdefault(name, dict(name=name, category='', aliases='', color='blue'))
                labels.append(name)
            files.append(dict(path=row['path'], tags=labels, starred='$STARRED' in parts, note=''))
        return self.merge(tags.values(), files)


def filter_files(rows, tags, view=0, selected=None, match_all=True, query='', kind='', days=0):
    selected = selected or set()
    words = query.casefold().split()
    since = (time.time() - days * 86400) * 1e9
    names = {key: (tag['name'] + ' ' + tag['aliases']).casefold() for key, tag in tags.items()}
    for row in rows:
        keys = row['tags']
        if bool(row['missing']) != (view == 3):
            continue
        if (view == 1 and not row['starred']) or (view == 2 and keys):
            continue
        if (kind and row['kind'] != kind) or (days and row['modified'] < since):
            continue
        if selected and not (selected <= keys if match_all else selected & keys):
            continue
        if words:
            text = ' '.join([row['path'].casefold(), row['note'].casefold(), *(names[key] for key in keys)])
            if not all(word in text for word in words):
                continue
        yield row


def export_csv(filename, rows, tags):
    def safe(value):
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value

    with open(filename, 'x', encoding='utf-8-sig', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(['相对路径', '标签', '星标', '备注', '字节', '状态'])
        for row in rows:
            labels = '；'.join(tags[key]['name'] for key in sorted(row['tags']))
            writer.writerow([safe(row['path']), safe(labels), '是' if row['starred'] else '否',
                             safe(row['note']), row['size'], '失联' if row['missing'] else '正常'])
