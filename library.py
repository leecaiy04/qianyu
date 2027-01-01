import csv
import calendar
from datetime import date
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
import sqlite3
import stat
import time
import tempfile
from contextlib import closing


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


def data_dir(root=None):
    """Return the per-library configuration directory."""
    if root is not None:
        return Path(root).resolve() / '.qianyu'
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'Qianyu'
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "qianyu"


def scan_scopes(paths):
    """Return disjoint, library-relative directory names. Empty means full scan."""
    selected = set()
    for path in sorted(set(paths)):
        if path == '.':
            return ()
        parts = path.split('/')
        if (Path(path).drive or any(not part or part.startswith(('.', '~$')) or
                                    part == '$$TGL.DATA' for part in parts) or
                (os.name == 'nt' and '\\' in path)):
            raise ValueError('请选择库内可见的子目录。')
        if not any(parent.as_posix() in selected for parent in Path(path).parents):
            selected.add(path)
    return tuple(sorted(selected))


def directory_id(folder):
    info = os.stat(folder, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or (os.name == 'nt' and
            info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError('目录已移动或变为链接，请核对资料库。')
    return str(info.st_dev), str(info.st_ino)


class FilenameRules:
    """Match the same literal keywords in the preview and on subsequent scans."""
    def __init__(self, rules):
        self.clues = {}
        for key, words in rules.items():
            for word in words:
                word = word.casefold()
                if word:
                    self.clues.setdefault(word[0], []).append((word,int(key)))

    def match(self, name):
        text = name.casefold()
        found = {}
        for first in set(text).intersection(self.clues):
            for word, key in self.clues[first]:
                previous = found.get(key,'')
                if (len(word),word) > (len(previous),previous) and word in text:
                    found[key] = word
        return found


class ScanCancelled(Exception):
    pass


class ScanConfirmation(Exception):
    """A manual refresh must explicitly acknowledge a different or empty root."""

    def __init__(self, identity, empty):
        self.state = identity, empty
        super().__init__('之前有文件的资料库现在为空。' if empty else '资料库根目录或挂载设备已改变。')


def scan(root, cancelled=lambda: False, progress=lambda count: None, directories=None, scopes=(),
         skip_directory=None):
    entries = {}
    root = os.fspath(root)
    excluded = os.path.normcase(str(data_dir().resolve()))
    folders = []
    guards = {}
    for scope in scan_scopes(scopes):
        folder = root
        for part in scope.split('/'):
            folder = os.path.join(folder, part)
            if os.path.normcase(folder) == excluded or (os.name == 'nt' and
                    os.stat(folder, follow_symlinks=False).st_file_attributes &
                    (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)):
                raise ValueError('请选择库内可见的子目录。')
            guards[folder] = directory_id(folder)
        folders.append((folder, scope + '/'))
    if not folders:
        folders.append((root, ''))
    while folders:
        if cancelled():
            return None
        folder, prefix = folders.pop()
        if directories is not None and len(directories) < 257:
            directories.append(folder)
        # A queued directory may have been replaced with a link since its parent was read.
        directory_id(folder)
        if skip_directory and skip_directory(Path(folder)):
            continue
        with os.scandir(folder) as listing:
            for item in listing:
                if cancelled():
                    return None
                if item.name.startswith((".", "~$")) or item.name == "$$TGL.DATA":
                    continue
                try:
                    item.name.encode("utf8")
                except UnicodeError as error:
                    raise OSError("文件名无法读取，已保留原索引。") from error
                if os.name == 'nt':
                    attributes = item.stat(follow_symlinks=False).st_file_attributes
                    if attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM):
                        continue
                    if item.is_dir(follow_symlinks=False) and attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                if item.is_dir(follow_symlinks=False) and os.path.normcase(item.path) != excluded:
                    folders.append((item.path, prefix + item.name + '/'))
                elif item.is_file(follow_symlinks=False):
                    info = os.stat(item.path) if os.name == 'nt' else item.stat(follow_symlinks=False)
                    entries[prefix + item.name] = (
                        str(info.st_dev), str(info.st_ino), info.st_size, info.st_mtime_ns)
                    if len(entries) % 500 == 0:
                        progress(len(entries))
    if any(directory_id(path) != identity for path, identity in guards.items()):
        raise OSError('扫描期间目录已改变，请重新刷新。')
    return entries


def singletons(entries):
    result = {}
    for name, key in entries.items():
        result[key] = None if key in result else name
    return result


def migrate_index(source, target):
    with tempfile.TemporaryDirectory(dir=str(target.parent)) as staging:
        snapshot = Path(staging) / 'index.sqlite3'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as old:
            with closing(sqlite3.connect(str(snapshot))) as new:
                old.backup(new, pages=256)
                if new.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise sqlite3.DatabaseError('旧索引未通过完整性检查')
        if not target.exists():
            os.replace(snapshot, target)


class Library:
    def __init__(self, folder):
        self.root = Path(folder).resolve()
        shared = data_dir(self.root)
        if shared.is_symlink() or any(part.lower() in ('.qianyu','.qianyu-sync') for part in self.root.parts):
            raise OSError('不能将配置目录用作资料库或链接到其他目录')
        digest = hashlib.sha256(os.fsencode(os.path.normcase(str(self.root)))).hexdigest()
        home = data_dir() / 'libraries' / digest
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = home / 'index.sqlite3'
        legacy = shared / 'index.sqlite3'
        if not legacy.exists():
            legacy = data_dir() / (digest + '.sqlite3')
        if self.database.is_symlink():
            raise OSError('索引不能为符号链接')
        if not self.database.exists() and legacy.exists():
            if legacy.is_symlink():
                raise OSError('旧索引不能为符号链接')
            migrate_index(legacy.resolve(), self.database)
        self.db = sqlite3.connect(str(self.database), timeout=0.25)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS preferences (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS documents (file INTEGER PRIMARY KEY REFERENCES files ON DELETE CASCADE,
                body TEXT NOT NULL);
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
            CREATE TABLE IF NOT EXISTS folders(path TEXT NOT NULL, tag INTEGER REFERENCES tags ON DELETE CASCADE,
                PRIMARY KEY(path,tag));
            CREATE TABLE IF NOT EXISTS file_moves(old TEXT PRIMARY KEY, destination TEXT);
            CREATE TABLE IF NOT EXISTS undo_links(file INTEGER REFERENCES files ON DELETE CASCADE,
                tag INTEGER REFERENCES tags ON DELETE CASCADE, added INTEGER, PRIMARY KEY(file,tag));
            CREATE TABLE IF NOT EXISTS rule_links(id INTEGER PRIMARY KEY AUTOINCREMENT,
                file INTEGER NOT NULL, tag INTEGER NOT NULL, word TEXT NOT NULL, UNIQUE(file,tag),
                FOREIGN KEY(file,tag) REFERENCES links(file,tag) ON DELETE CASCADE);
            CREATE INDEX IF NOT EXISTS rule_tag ON rule_links(tag);
            CREATE TABLE IF NOT EXISTS undo_rule_links(file INTEGER NOT NULL, tag INTEGER NOT NULL,
                word TEXT NOT NULL, PRIMARY KEY(file,tag),
                FOREIGN KEY(file,tag) REFERENCES undo_links(file,tag) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS config_folders(path TEXT NOT NULL, tag INTEGER NOT NULL,
                source TEXT NOT NULL, PRIMARY KEY(path,tag));
            CREATE TABLE IF NOT EXISTS config_files(path TEXT NOT NULL, tag INTEGER REFERENCES tags ON DELETE CASCADE,
                PRIMARY KEY(path,tag));
        """)

    def option(self, name, default=None):
        row = self.db.execute('SELECT value FROM preferences WHERE name=?', (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def configure(self, name, value):
        with self.db:
            self.set_option(name, value)

    def set_option(self, name, value):
        self.db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)', (name,json.dumps(value)))

    def root_identity(self):
        previous = self.option('scan_root')
        if not previous:
            manifest = self.option('scan_manifest', {})
            previous = manifest.get('directories', {}).get('', {}).get('key', [])[:2]
        return tuple(previous)

    def refresh_index(self, scopes=(), cancelled=lambda: False, progress=lambda count: None,
                      directories=None, confirmed=None):
        scopes = scan_scopes(scopes)
        prior, identity = self.root_identity(), directory_id(self.root)
        if prior and prior != identity and (scopes or not confirmed or confirmed[0] != identity):
            raise ScanConfirmation(identity, False)
        entries = scan(self.root, cancelled, progress, directories, scopes)
        if entries is None or cancelled():
            return
        if directory_id(self.root) != identity:
            raise OSError('扫描期间资料库已改变，请核对挂载并重新刷新。')
        empty = not scopes and not entries and bool(self.db.execute(
            'SELECT 1 FROM files WHERE missing=0 LIMIT 1').fetchone())
        if empty and confirmed != (identity, True):
            raise ScanConfirmation(identity, True)
        # Folder configs are metadata, so reload them even when no file changed.
        try:
            config_changed = self.sync_folder_configs(cancelled)
        except ScanCancelled:
            return
        # Build on the scanner thread, including for existing libraries.
        self.db.execute('CREATE INDEX IF NOT EXISTS file_identity ON files(dev,inode)')
        before = self.db.total_changes
        try:
            moves = self.sync(entries, scopes, cancelled)
        except ScanCancelled:
            return
        changed = config_changed or self.db.total_changes != before
        if not scopes and (prior != identity or not self.option('scan_root')):
            with self.db:
                self.set_option('scan_root', identity)
                self.db.execute("DELETE FROM preferences WHERE name='scan_manifest'")
        return len(entries), moves, changed

    def sync_folder_configs(self, cancelled=lambda:False):
        """Read read-only .qianyu/tags.json files and rebuild their inherited links."""
        from prepare_import import validate_plan
        sources, plans = [], []
        for directory, names, files in os.walk(self.root):
            if cancelled():
                raise ScanCancelled()
            metadata = Path(directory) / '.qianyu'
            if '.qianyu' in names and not metadata.is_symlink():
                for target, filename in ((sources, 'tags.json'), (plans, 'plan.json')):
                    config = metadata / filename
                    if not config.is_symlink() and config.is_file():
                        target.append(config)
            names[:] = [name for name in names
                        if name.lower() not in ('.qianyu', '.qianyu-sync')
                        and not name.startswith('.') and name != '$$TGL.DATA']
        desired = []
        definitions = {}
        warnings = []
        for config in sources:
            if cancelled():
                raise ScanCancelled()
            try:
                raw = json.loads(config.read_text(encoding='utf-8-sig'))
                if not isinstance(raw,dict) or raw.get('format') != 'qianyu-folder-1':
                    raise ValueError('format 必须为 qianyu-folder-1')
                records = raw.get('tags',[])
                if not isinstance(records,list) or not records:
                    raise ValueError('tags 必须是非空数组')
                directory = config.parent.parent.resolve().relative_to(self.root).as_posix()
                directory = '.' if directory == '.' else directory
                for record in records:
                    if isinstance(record,str):
                        record = dict(name=record,category='',color='blue',aliases='')
                    if not isinstance(record,dict) or set(record) != {'name','category','color','aliases'}:
                        raise ValueError('每个标签必须包含 name、category、color、aliases')
                    if not all(isinstance(record.get(field), str)
                               for field in ('name', 'category', 'color', 'aliases')):
                        raise ValueError('标签字段必须是文本')
                    name = record['name'].strip()
                    category = record['category'].strip()
                    if (not name or len(name)>120 or '/' in name or name.startswith('#') or
                            record['color'] not in COLORS or any('\0' in v for v in record.values())):
                        raise ValueError('标签定义无效：' + name)
                    definitions.setdefault(name.casefold(), (name,category,record['color'],
                                                              record['aliases'].strip()))
                    desired.append((directory,name,config.as_posix()))
            except (OSError,UnicodeError,ValueError,json.JSONDecodeError) as error:
                warnings.append('%s：%s' % (config.relative_to(self.root), error))
        specific = {}
        for config in plans:
            if cancelled():
                raise ScanCancelled()
            try:
                with config.open('rb') as stream:
                    data = stream.read(16*1024*1024+1)
                if len(data)>16*1024*1024:
                    raise ValueError('目录计划过大')
                plan = json.loads(data.decode('utf-8-sig'))
                rules, files = validate_plan(plan)
                if rules:
                    raise ValueError('自动计划只允许逐文件标签')
                parent = config.parent.parent.relative_to(self.root)
                for record in plan['tags']:
                    definitions.setdefault(record['name'].casefold(), tuple(record[k] for k in
                        ('name','category','color','aliases')))
                for path,names in files.items():
                    specific.setdefault((parent/path).as_posix(),set()).update(names)
            except (OSError,ValueError,RecursionError,TypeError) as error:
                warnings.append('%s：%s' % (config.relative_to(self.root), error))
        previous_warnings = self.option('folder_config_warnings')
        with self.db:
            old = set(self.db.execute('SELECT path,tag,source FROM config_folders'))
            self.db.execute('''DELETE FROM folders WHERE EXISTS
                (SELECT 1 FROM config_folders c WHERE c.path=folders.path AND c.tag=folders.tag)''')
            self.db.execute('DELETE FROM config_folders')
            keys = {}
            for name,category,color,aliases in definitions.values():
                row = self.db.execute('SELECT id FROM tags WHERE name=?',(name,)).fetchone()
                key = row[0] if row else self.db.execute(
                    'INSERT INTO tags(name,category,color,aliases) VALUES(?,?,?,?)',
                    (name,category,color,aliases)).lastrowid
                keys[name.casefold()] = key
            for directory,tag_name,source in desired:
                key = keys[tag_name.casefold()]
                self.db.execute('INSERT OR IGNORE INTO folders VALUES(?,?)',(directory,key))
                self.db.execute('INSERT OR IGNORE INTO config_folders VALUES(?,?,?)',(directory,key,source))
            prior = set(map(tuple,self.db.execute('SELECT path,tag FROM config_files')))
            wanted = {(path,keys[name.casefold()]) for path,names in specific.items() for name in names}
            self.db.executemany('DELETE FROM config_files WHERE path=? AND tag=?', prior-wanted)
            self.db.executemany('INSERT INTO config_files VALUES(?,?)', wanted-prior)
            if cancelled():
                raise ScanCancelled()
            if warnings != previous_warnings:
                self.set_option('folder_config_warnings',warnings)
        current = set(self.db.execute('SELECT path,tag,source FROM config_folders'))
        return old != current or prior != wanted or warnings != previous_warnings

    def sync(self, entries, scopes=(), cancelled=lambda: False):
        def check_cancelled():
            if cancelled():
                raise ScanCancelled()

        def old_rows():
            query = 'SELECT path,dev,inode,size,modified,missing FROM files'
            if not scopes:
                yield from self.db.execute(query)
            for scope in scopes:
                # Binary path order places all descendants in [dir/, dir0).
                yield from self.db.execute(query + ' WHERE path>=? AND path<?', (scope+'/', scope+'0'))

        old, missing = {}, set()
        for path, dev, inode, size, modified, lost in old_rows():
            check_cancelled()
            old[path] = (dev, inode, size, modified)
            if lost:
                missing.add(path)
        gone = old.keys() - entries.keys() - missing
        changed = {path for path, key in entries.items() if path in missing or old.get(path) != key}
        if not gone and not changed:
            return 0
        if scopes:
            new_keys = {entries[path] for path in changed if path not in old and entries[path][1] != '0'}
            if new_keys:
                # A partial scan cannot disambiguate another hard link from a move into this subtree.
                for key in new_keys:
                    check_cancelled()
                    matches = self.db.execute('''SELECT path FROM files WHERE dev=? AND inode=?
                                                 AND size=? AND modified=?''',key)
                    if any(path not in old for path, in matches):
                        raise ValueError('发现可能跨目录移动或有硬链接的文件。请按 F5 核对全库。')
        moves = []
        if (gone or missing) and changed:
            before, after = singletons(old), singletons(entries)
            for name in changed:
                key = entries[name]
                prior = before.get(key)
                if prior and key[1] != '0' and prior not in entries and name not in old and after[key]:
                    moves.append((name, prior))
                    gone.discard(prior)
        with self.db:
            check_cancelled()
            if moves and self.option('cloud',{}).get('mode'):
                self.db.executemany('UPDATE file_moves SET destination=? WHERE destination=?',moves)
                self.db.executemany('INSERT OR REPLACE INTO file_moves(destination,old) VALUES(?,?)',moves)
            self.db.executemany('UPDATE files SET path=?,missing=0 WHERE path=?', moves)
            self.db.executemany('UPDATE files SET missing=1 WHERE path=?', ((path,) for path in gone))
            self.db.executemany('DELETE FROM documents WHERE file=(SELECT id FROM files WHERE path=?)',
                                ((path,) for path in changed if path in old))
            self.db.executemany('''INSERT INTO files(path,dev,inode,size,modified) VALUES(?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET dev=excluded.dev,inode=excluded.inode,
                size=excluded.size,modified=excluded.modified,missing=0''',
                                ((name, *entries[name]) for name in changed))
            rules = self.option('rules', {})
            if rules:
                self.apply_rules(rules, changed, check_cancelled)
            check_cancelled()
        return len(moves)

    def apply_rules(self, rules, paths, check_cancelled=lambda:None):
        matcher = FilenameRules(rules)
        folders = {}
        for directory,key in self.db.execute('SELECT path,tag FROM folders'):
            folders.setdefault(directory,set()).add(key)
        for path in paths:
            check_cancelled()
            hits = matcher.match(path.rsplit('/',1)[-1])
            if not hits:
                continue
            row = self.db.execute('SELECT id FROM files WHERE path=? AND missing=0',(path,)).fetchone()
            if not row:
                continue
            for key,word in hits.items():
                if folders and any(key in folders.get(p.as_posix(),()) for p in Path(path).parents):
                    continue
                if self.db.execute('INSERT OR IGNORE INTO links VALUES(?,?)',(row[0],key)).rowcount:
                    self.db.execute('INSERT INTO rule_links(file,tag,word) VALUES(?,?,?)',(row[0],key,word))

    def relink(self, source, path):
        target = self.db.execute('SELECT id FROM files WHERE path=? AND missing=0', (path,)).fetchone()
        if not target:
            raise ValueError('请先将目标文件放入当前资料库并刷新。')
        with self.db:
            row = self.db.execute('SELECT note,starred FROM files WHERE id=? AND missing=1', (source,)).fetchone()
            if not row:
                raise ValueError('原文件已恢复，请重新检查。')
            self.db.execute('INSERT OR IGNORE INTO links SELECT ?,tag FROM links WHERE file=?',(target[0], source))
            self.db.execute('''UPDATE files SET starred=max(starred,?),note=CASE WHEN note='' THEN ?
                WHEN ?='' OR note=? THEN note ELSE note||char(10)||? END WHERE id=?''',
                            (row['starred'], row['note'], row['note'], row['note'], row['note'], target[0]))
            self.db.execute('DELETE FROM files WHERE id=?', (source,))

    def merge_tags(self, source, target):
        tags = self.tags()
        if source == target or source not in tags or target not in tags:
            raise ValueError('请选择两个不同的标签。')
        aliases = [tags[target]['aliases'], tags[source]['name'], tags[source]['aliases']]
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO links SELECT file,? FROM links WHERE tag=?',(target,source))
            self.db.execute('UPDATE tags SET aliases=? WHERE id=?',('，'.join(filter(None, aliases)),target))
            self.remove_tag(source, target)

    def rename_tags(self, updates):
        with self.db:
            for key in updates:
                self.db.execute('UPDATE tags SET name=hex(randomblob(24)) WHERE id=?', (key,))
            for key, name in updates.items():
                if not name.strip() or len(name) > 120:
                    raise ValueError('名称为空或超过 120 字。')
                self.db.execute('UPDATE tags SET name=? WHERE id=?', (name.strip(), key))

    def tags(self):
        return {row['id']: dict(row) for row in self.db.execute(
            'SELECT * FROM tags ORDER BY category COLLATE NOCASE,name COLLATE NOCASE')}

    def files(self):
        rows = {}
        empty = frozenset()
        folders, inherited = {}, {}
        for path, key in self.db.execute('SELECT path,tag FROM folders'):
            folders.setdefault(path,set()).add(key)
        for row in self.db.execute('SELECT id,path,size,modified,missing,starred,note FROM files ORDER BY modified DESC,path'):
            name = row['path'].rsplit('/', 1)[-1]
            tags = empty
            if folders:
                parent = row['path'].rpartition('/')[0]
                if parent not in inherited:
                    current, keys = parent, set(folders.get('.',empty))
                    while current:
                        keys.update(folders.get(current,empty))
                        current = current.rpartition('/')[0]
                    inherited[parent] = frozenset(keys) if keys else empty
                tags = inherited[parent]
            rows[row['id']] = dict(row, tags=tags, inherited=tags, direct=empty, name=name,
                                   kind=EXTENSIONS.get(name.rpartition('.')[2].lower() if '.' in name else '', '其他'))
        for item, tag in self.db.execute('SELECT f.id,c.tag FROM config_files c JOIN files f ON f.path=c.path'):
            rows[item]['inherited'] |= {tag}
            rows[item]['tags'] = rows[item]['inherited']
        for item, tag in self.db.execute('SELECT file,tag FROM links'):
            row = rows[item]
            row['direct'] |= {tag}
            row['tags'] = row['direct'] | row['inherited'] if row['inherited'] else row['direct']
        return list(rows.values())

    def folder_tag(self, path, key, remove=False):
        with self.db:
            if remove:
                self.db.execute('DELETE FROM folders WHERE path=? AND tag=?',(path,key))
            else:
                self.db.execute('INSERT OR IGNORE INTO folders VALUES(?,?)',(path,key))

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
            self.remove_tag(key)

    def remove_tag(self, key, target=None):
        rules = self.option('rules', {})
        words = rules.pop(str(key), [])
        if words and target is not None:
            rules[str(target)] = sorted(set(words + rules.get(str(target), [])))
        self.set_option('rules', rules)
        saved = self.option('filters', {})
        for name, state in list(saved.items()):
            if key in state['tags']:
                if target is None:
                    del saved[name]
                else:
                    state['tags'] = sorted((set(state['tags']) - {key}) | {target})
        self.set_option('filters', saved)
        for field in ('pins','recent_tags'):
            values = [target if item==key else item for item in self.option(field,[])]
            self.set_option(field,list(dict.fromkeys(filter(None,values))))
        if target:
            self.db.execute('INSERT OR IGNORE INTO folders SELECT path,? FROM folders WHERE tag=?',(target,key))
        self.db.execute('DELETE FROM tags WHERE id=?', (key,))

    def assign(self, ids, add=(), remove=()):
        with self.db:
            self.db.execute('DELETE FROM undo_links')
            self.db.executemany('INSERT INTO undo_links SELECT ?,?,1 WHERE NOT EXISTS (SELECT 1 FROM links WHERE file=? AND tag=?)',
                                ((item,tag,item,tag) for item in ids for tag in add))
            self.db.executemany('INSERT INTO undo_links SELECT file,tag,0 FROM links WHERE file=? AND tag=?',
                                ((item,tag) for item in ids for tag in remove))
            if add:
                self.set_option('recent_tags',list(dict.fromkeys([*add,*self.option('recent_tags',[])]))[:9])
            self.db.executemany('INSERT OR IGNORE INTO links VALUES(?,?)',
                                ((item, tag) for item in ids for tag in add))
            if remove:
                self.remember_rule_links()
            self.db.executemany('DELETE FROM links WHERE file=? AND tag=?',
                                ((item, tag) for item in ids for tag in remove))

    def remember_rule_links(self):
        self.db.execute('''INSERT INTO undo_rule_links SELECT file,tag,word FROM undo_links
            JOIN rule_links USING(file,tag) WHERE added=0''')

    def undo(self):
        with self.db:
            self.db.execute('DELETE FROM links WHERE (file,tag) IN (SELECT file,tag FROM undo_links WHERE added=1)')
            self.db.execute('''DELETE FROM undo_rule_links WHERE (file,tag) IN
                (SELECT file,tag FROM links JOIN undo_rule_links USING(file,tag))''')
            self.db.execute('INSERT OR IGNORE INTO links SELECT file,tag FROM undo_links WHERE added=0')
            self.db.execute('INSERT INTO rule_links(file,tag,word) SELECT file,tag,word FROM undo_rule_links')
            self.db.execute('DELETE FROM undo_links')

    def star(self, ids, value):
        with self.db:
            self.db.executemany('UPDATE files SET starred=? WHERE id=?',
                                ((int(value), item) for item in ids))

    def note(self, item, text):
        with self.db:
            self.db.execute('UPDATE files SET note=? WHERE id=?', (text, item))

    def backup(self, filename, password=None):
        tags = self.tags()
        files = [{'path': row['path'], 'starred': row['starred'], 'note': row['note'],
                  'tags': [tags[key]['name'] for key in sorted(row['tags'])]} for row in self.files()
                 if row['tags'] or row['note'] or row['starred']]
        data = {'format':'qianyu-1','tags':list(tags.values()),'files':files}
        if password is not None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            import hashlib
            salt, nonce = os.urandom(16), os.urandom(12)
            header = b'QYB1' + salt + nonce
            key = hashlib.pbkdf2_hmac('sha256',password.encode(),salt,600000)
            blob = AESGCM(key).encrypt(nonce,json.dumps(data,ensure_ascii=False).encode(),header)
            with open(filename,'xb') as output:
                output.write(header + blob)
        else:
            with open(filename, 'x', encoding='utf8') as output:
                json.dump(data,output,ensure_ascii=False,indent=2)

    def restore(self, filename, password=None):
        if password is not None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.exceptions import InvalidTag
            import hashlib
            with open(filename,'rb') as source:
                header = source.read(32)
                if len(header)!=32 or header[:4]!=b'QYB1':
                    raise ValueError('无效的加密备份')
                key = hashlib.pbkdf2_hmac('sha256',password.encode(),header[4:20],600000)
                try:
                    data = json.loads(AESGCM(key).decrypt(header[20:],source.read(),header))
                except InvalidTag:
                    raise ValueError('密码错误或备份已损坏') from None
        else:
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


def inline_tags(text):
    seen = set()
    for match in re.finditer(r'(?<![\w/#\\])#([\w-]+(?:/[\w-]+)*)(?![\w/-])', text):
        path = match.group(1)
        if path.casefold() in seen or any(part.isdecimal() or len(part)>120 for part in path.split('/')):
            continue
        seen.add(path.casefold())
        yield path
        if len(seen)>=100:
            return


def related_tags(rows, key, stop):
    counts = Counter()
    for index,row in enumerate(rows):
        if index%256==0 and stop():
            return []
        if not row['missing'] and key in row['tags']:
            counts.update(row['tags'])
    counts.pop(key,None)
    return counts.most_common(30)


def split_query(query):
    words, branches = [], []
    for word in query.casefold().split():
        prefix = '-tag:' if word.startswith('-tag:') else 'tag:'
        path = word[len(prefix):].lstrip('#').strip('/')
        if word.startswith(prefix) and path:
            branches.append((path, prefix == '-tag:'))
        else:
            words.append(word)
    return words, branches


def tag_path(tag):
    parts = [part.strip() for part in tag['category'].split('/') if part.strip()]
    return '/'.join(parts + [tag['name']])


def date_span(value):
    match = re.fullmatch(r'(\d{4})(?:[-._/年](\d{1,2})(?:[-._/月](\d{1,2})日?|月)?|年)?',value.strip())
    if not match:
        return
    year,month,day = (int(part) if part else None for part in match.groups())
    # Zero fields mean that the next time component was not specified.
    if day == 0:
        day = None
    if month == 0:
        if day is not None:
            return
        month = None
    try:
        first = date(year,month if month is not None else 1,day if day is not None else 1)
        last = first if day else date(year,month,calendar.monthrange(year,month)[1]) if month else date(year,12,31)
        return first.isoformat(),last.isoformat()
    except ValueError:
        return


TIME_TOKEN = re.compile(
    r'(?<!\d)(?:'
    r'(?:19|20)\d{2}\d{2}\d{2}|'
    r'(?:19|20)\d{2}年\d{1,2}月(?:\d{1,2}日?)?|'
    r'(?:19|20)\d{2}[-._/]\d{1,2}(?:[-._/]\d{1,2})?|'
    r'(?:19|20)\d{2}(?!\d|[-._/]\d|年\d)'
    r')(?!\d)')


def format_time_label(year, month=None, day=None):
    """Format a time tag as ISO-like year, month, and day fields."""
    if day == 0:
        day = None
    if month in (None, 0):
        return '%04d-00' % year
    if day is None:
        return '%04d-%02d' % (year, month)
    return '%04d-%02d-%02d' % (year, month, day)


def time_label(value):
    """Validate one date-like token and return its canonical time label."""
    token = value.strip()
    if re.fullmatch(r'(?:19|20)\d{6}', token):
        return format_time_label(int(token[:4]),int(token[4:6]),int(token[6:])) \
            if date_span('%s-%s-%s' % (token[:4],token[4:6],token[6:])) else None
    match = re.fullmatch(r'((?:19|20)\d{2})年(\d{1,2})月(?:(\d{1,2})日?)?', token)
    if match:
        year, month, day = (int(part) if part else None for part in match.groups())
        if not date_span(token):
            return
        return format_time_label(year,month,day)
    match = re.fullmatch(r'((?:19|20)\d{2})[-._/](\d{1,2})(?:[-._/](\d{1,2}))?', token)
    if match:
        year, month, day = (int(part) if part else None for part in match.groups())
        if not date_span(token):
            return
        return format_time_label(year,month,day)
    if re.fullmatch(r'(?:19|20)\d{2}', token):
        return format_time_label(int(token),None,None)


def filename_time_labels(text):
    for match in TIME_TOKEN.finditer(text):
        label = time_label(match.group())
        if label:
            yield label


FILE_DATE = re.compile(r'(?<!\d)((?:19|20)\d{2})(?:(\d{2})(\d{2})|[-._年](\d{1,2})[-._月](\d{1,2})日?)(?!\d)')


def filename_dates(text):
    for year, compact_month, compact_day, month, day in FILE_DATE.findall(text):
        span = date_span('-'.join((year, month or compact_month, day or compact_day)))
        if span:
            yield span[0]


def time_field(tag):
    path = tag_path(tag).lstrip('#')
    for prefix in ('时间/','日期/','时间:','时间：'):
        if path.startswith(prefix):
            path = path[len(prefix):]
            break
    for text in (path,tag['name'].lstrip('#')):
        parts = re.split(r'\s*(?:至|~|～|—|\.\.)\s*',text)
        if len(parts)==1:
            span = date_span(text)
            if span:
                return span
        elif len(parts)==2:
            start,end = map(date_span,parts)
            if start and end and start[0]<=end[1]:
                return start[0],end[1]


def numeric_field(tag):
    """Return an integer carried by a sequence-like tag, if it has one."""
    path = tag_path(tag).lstrip('#')
    category = tag.get('category','').casefold()
    if not any(word in category for word in ('数字','序号','编号','number','sequence')):
        if time_field(tag) or not re.fullmatch(r'd{1,12}', tag.get('name','').strip()):
            return
    if time_field(tag):
        return
    text = tag.get('name','').strip() if any(
        word in category for word in ('数字','序号','编号','number','sequence')) else path
    match = re.fullmatch(r'(?:序号|编号|no\.?|#)?\s*0*(\d{1,12})', text, re.I)
    return int(match.group(1)) if match else None


def match_tag_expression(keys, expression):
    """Evaluate a JSON-safe recursive tag expression against a file's tags."""
    if not expression:
        return True
    op = expression.get('op','all')
    items = expression.get('items')
    if items is None:
        tags = set(expression.get('tags',[]))
        if op == 'any':
            return bool(keys & tags)
        if op == 'none':
            return not (keys & tags)
        return tags <= keys
    values = [match_tag_expression(keys,item) for item in items]
    if op == 'any':
        return any(values)
    if op == 'none':
        return not any(values)
    return all(values)


def folder_counts(rows):
    """Return total non-missing file count and recursive counts per relative folder path."""
    counts = Counter()
    total = 0
    for row in rows:
        if row['missing']:
            continue
        total += 1
        parent = row['path'].rpartition('/')[0]
        if not parent:
            counts['.'] += 1
            continue
        parts = parent.split('/')
        for depth in range(1, len(parts) + 1):
            counts['/'.join(parts[:depth])] += 1
    return total, counts


def filter_files(rows, tags, view=0, selected=None, match_all=True, query='', kind='', days=0,
                 hits=None, stop=lambda:False, period=None, tag_expression=None,
                 numeric=None, period_overlap=False, folder=''):
    selected = selected or set()
    words, branches = split_query(query)
    conditions = []
    if period:
        start,end = period
        matching = set()
        for key,tag in tags.items():
            span = time_field(tag)
            if span and span[0]<=end and span[1]>=start:
                if (span[0]<start or span[1]>end) and not period_overlap and not re.search(r'至|~|～|—|\.\.',tag_path(tag)):
                    continue
                matching.add(key)
        conditions.append((matching,False))
    if branches:
        paths = {key:tag_path(tag).casefold()+'/' for key,tag in tags.items()}
        for path, excluded in branches:
            matching = {key for key,value in paths.items() if value.startswith(path+'/')
                        or tags[key]['name'].casefold()==path}
            conditions.append((matching,excluded))
    since = (time.time() - days * 86400) * 1e9
    names = {key: (tag['name'] + ' ' + tag['aliases']).casefold() for key, tag in tags.items()}
    folder_prefix = (folder + '/') if folder and folder != '.' else ''
    for number, row in enumerate(rows):
        if number % 256 == 0 and stop():
            return
        keys = row['tags']
        if bool(row['missing']) != (view == 3):
            continue
        if (view == 1 and not row['starred']) or (view == 2 and keys):
            continue
        if folder:
            if folder == '.':
                if '/' in row['path']:
                    continue
            elif not row['path'].startswith(folder_prefix):
                continue
        if (kind and row['kind'] != kind) or (days and row['modified'] < since):
            continue
        if tag_expression and not match_tag_expression(keys,tag_expression):
            continue
        if not tag_expression and selected and not (selected <= keys if match_all else selected & keys):
            continue
        if numeric:
            values = {numeric_field(tags[key]) for key in keys if key in tags}
            values.discard(None)
            low, high = numeric
            if not any(low <= value <= high for value in values):
                continue
        if conditions and any(keys.isdisjoint(matching) != excluded for matching,excluded in conditions):
            continue
        remaining = hits.get(row['id'],words) if hits else words
        if remaining:
            text = ' '.join([row['path'].casefold(), row['note'].casefold(), *(names[key] for key in keys)])
            if not all(word in text for word in remaining):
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
