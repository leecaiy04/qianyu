import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import uuid
import zlib
from contextlib import closing

from library import COLORS, TYPES


MAX_BYTES = 16 * 1024 * 1024
FILENAME = re.compile(r'qy1-([0-9]{15})-([a-f0-9]{32})-([a-f0-9]{64})\.json')
OPTIONAL = {'rule': 'rules', 'filter': 'filters'}
LOCAL = dict(rules=True, filters=True)


def recovery_files(library):
    return sorted(library.database.with_suffix('.history').glob('*.qy'), reverse=True)


def checkpoint(library):
    folder = library.database.with_suffix('.history')
    folder.mkdir(mode=0o700, exist_ok=True)
    with library.db:
        library.db.execute('BEGIN')
        data = snapshot(library, LOCAL)
        names = {key:tag['name'] for key,tag in library.tags().items()}
        for path, key in library.db.execute('SELECT path,tag FROM folders ORDER BY path,tag'):
            data['folder', path, names[key]] = True
    blob = pack(data)
    previous = recovery_files(library)
    if previous and previous[0].read_bytes() == blob:
        return
    target = folder / ('%019d-%s.qy' % (time.time_ns(),hashlib.sha256(blob).hexdigest()))
    atomic_write(folder, target.name, blob)
    for expired in previous[13:]:
        expired.unlink()


def recover(library, path):
    blob = path.read_bytes()
    if path.is_symlink() or not path.stem.endswith('-'+hashlib.sha256(blob).hexdigest()):
        raise ValueError('本机恢复点校验失败，未修改资料库。')
    data = unpack(blob)
    checkpoint(library)
    with library.db:
        library.db.execute('BEGIN IMMEDIATE')
        actual = snapshot(library, LOCAL)
        for key in data:
            if key[0] in ('link','star','note') and not library.db.execute(
                    'SELECT 1 FROM files WHERE path=?',(key[1],)).fetchone():
                raise ValueError('备份中有无法匹配的文件，请核对路径：' + key[1])
        materialize(library,actual,data,LOCAL)
        library.db.execute('DELETE FROM folders')
        library.db.executemany('INSERT INTO folders SELECT ?,id FROM tags WHERE name=?',
                               (key[1:] for key in data if key[0]=='folder'))


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf8')


def unpack(blob):
    return {tuple(key): value for key, value in json.loads(zlib.decompress(blob))}


def pack(data):
    return zlib.compress(encode(list(data.items())), 1)


def valid_path(path):
    return isinstance(path, str) and '\\' not in path and '\0' not in path and all(
        part not in ('', '.', '..') for part in path.split('/'))


class Folder:
    def __init__(self, root, folder, create=True):
        root = Path(root).resolve()
        shared = root / '.qianyu' / 'sync'
        requested = Path(folder).resolve()
        if requested == shared:
            if not root.is_dir() or shared.parent.is_symlink() or shared.is_symlink() or shared.resolve() != shared:
                raise ValueError('资料库不可用或同步目录指向其他位置。')
            if create:
                shared.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif not shared.exists():
                if shared.parent.exists() and not shared.parent.is_dir():
                    raise ValueError('配置路径不是目录。')
                self.folder = shared
                return
        self.folder = requested.resolve(strict=True)
        if self.folder == root or (root in self.folder.parents and self.folder != shared) or not self.folder.is_dir():
            raise ValueError('请选择资料库外的独立同步文件夹。')

    def names(self):
        if not self.folder.exists():
            raise FileNotFoundError('同步目录不可用，请检查挂载。')
        return {entry.name for entry in self.folder.iterdir() if FILENAME.fullmatch(entry.name)}

    def read(self, name):
        path = self.folder / name
        if path.is_symlink() or not path.is_file() or path.resolve() != path:
            raise ValueError('同步记录不是普通文件。')
        with path.open('rb') as source:
            return source.read(MAX_BYTES + 1)

    def write(self, name, content):
        atomic_write(self.folder, name, content)


def atomic_write(folder, name, content):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.qy-', delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, folder / name)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def snapshot(library, config):
    tags = library.tags()
    names = {key: tag['name'] for key, tag in tags.items()}
    data = {('tag', name): [tags[key][field] for field in ('category','color','aliases')]
            for key, name in names.items()}
    for path, note, star in library.db.execute("SELECT path,note,starred FROM files WHERE note!='' OR starred=1"):
        if note:
            data['note', path] = note
        if star:
            data['star', path] = True
    for path, key in library.db.execute('SELECT path,tag FROM links JOIN files ON files.id=links.file'):
        data['link', path, names[key]] = True
    if config['rules']:
        for key, words in library.option('rules', {}).items():
            data['rule', names[int(key)]] = words
    if config['filters']:
        for name, state in library.option('filters', {}).items():
            data['filter', name] = dict(state, tags=sorted(names[key] for key in state['tags']))
    return data


def enabled(key, config):
    return key[0] not in OPTIONAL or config[OPTIONAL[key[0]]]


def validate(key, value):
    if not isinstance(key, list) or len(key) not in (2,3) or not all(isinstance(part,str) and part for part in key):
        return False
    kind, name = key[:2]
    if kind not in ('tag','link','star','note','rule','filter') or len(key) != (3 if kind == 'link' else 2):
        return False
    if kind in ('link','star','note') and not valid_path(name):
        return False
    if value is None:
        return True
    if kind == 'tag':
        return (name == name.strip() and len(name) <= 120 and isinstance(value,list) and len(value)==3
                and all(isinstance(part,str) for part in value) and value[1] in COLORS)
    if kind == 'note':
        return isinstance(value,str) and bool(value)
    if kind == 'rule':
        return isinstance(value,list) and all(isinstance(word,str) and word.strip() for word in value)
    if kind == 'filter':
        if isinstance(value,dict) and value.get('period') is not None:
            from datetime import date
            period = value['period']
            if not isinstance(period,list) or len(period)!=2:
                return False
            try:
                if any(date.fromisoformat(x).isoformat()!=x for x in period) or period[0]>period[1]:
                    return False
            except (ValueError,TypeError):
                return False
        return (isinstance(value,dict) and isinstance(value.get('query'),str) and type(value.get('view')) is int
                and value['view'] in range(4)
                and isinstance(value.get('fulltext'),bool) and isinstance(value.get('tags'),list)
                and all(isinstance(tag,str) for tag in value['tags']) and isinstance(value.get('options'),list)
                and len(value['options']) == 4 and all(type(number) is int and 0 <= number < limit
                for number,limit in zip(value['options'],(len(TYPES)+2,4,3,2))))
    return value is True


def split_batches(changes):
    """Keep complete changes together and bound each JSON file by its encoded size."""
    start = 0
    buffer = bytearray(b'[')
    for index, change in enumerate(changes):
        key, value, parent = change
        if not validate(key, value) or not isinstance(parent, str):
            raise ValueError('本次变更含跨平台不兼容的路径或标签。')
        encoded = encode(change)
        if len(encoded) + 2 > MAX_BYTES:
            raise ValueError('单条同步记录超过 16 MiB，请缩短对应备注或标签。')
        if index > start and len(buffer) + len(encoded) + 2 > MAX_BYTES:
            buffer.extend(b']')
            yield changes[start:index], bytes(buffer)
            start = index
            buffer = bytearray(b'[')
        if index > start:
            buffer.extend(b',')
        buffer.extend(encoded)
    if changes:
        buffer.extend(b']')
        yield changes[start:], bytes(buffer)


def decode_batch(name, content):
    match = FILENAME.fullmatch(name)
    if not match or len(content)>MAX_BYTES or hashlib.sha256(content).hexdigest() != match[3]:
        raise ValueError('同步记录不完整或校验失败：' + name)
    changes = json.loads(content)
    if not isinstance(changes,list):
        raise ValueError('同步记录格式错误')
    for key, value, parent in changes:
        if not validate(key,value) or not isinstance(parent,str):
            raise ValueError('同步记录包含无效字段。')
    return changes


def materialize(library, actual, desired, config):
    db = library.db
    changed = {key for key in actual.keys() | desired.keys() if actual.get(key) != desired.get(key)}
    for key in changed:
        if key[0]=='tag' and key not in desired:
            found = db.execute('SELECT id FROM tags WHERE name=?',(key[1],)).fetchone()
            if found:
                library.remove_tag(found[0])
    for key in changed:
        if key[0]=='tag' and key in desired:
            db.execute('''INSERT INTO tags(name,category,color,aliases) VALUES(?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET category=excluded.category,color=excluded.color,aliases=excluded.aliases''',
                       (key[1], *desired[key]))
    tags = {tag['name']: key for key,tag in library.tags().items()}
    pending = False
    for key in changed:
        kind, path = key[:2]
        value = desired.get(key)
        if kind == 'note':
            pending |= not db.execute('UPDATE files SET note=? WHERE path=?',(value or '',path)).rowcount
        elif kind == 'star':
            pending |= not db.execute('UPDATE files SET starred=? WHERE path=?',(int(bool(value)),path)).rowcount
        elif kind == 'link' and key[2] in tags:
            if value:
                pending |= not db.execute('INSERT OR IGNORE INTO links SELECT id,? FROM files WHERE path=?',
                                          (tags[key[2]],path)).rowcount
            else:
                db.execute('DELETE FROM links WHERE file=(SELECT id FROM files WHERE path=?) AND tag=?',
                           (path,tags[key[2]]))
    if config['rules']:
        rules = {str(tags[key[1]]):value for key,value in desired.items() if key[0]=='rule' and key[1] in tags}
        if library.option('rules',{}) != rules:
            library.set_option('rules',rules)
    if config['filters']:
        filters = {key[1]:dict(value,tags=sorted(tags[name] for name in value['tags']))
                   for key,value in desired.items() if key[0]=='filter' and all(name in tags for name in value['tags'])}
        if library.option('filters',{}) != filters:
            library.set_option('filters',filters)
    return pending


def sync_overview(database, space):
    """Inspect only this library's local queue. Do not create a journal or contact the server."""
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_log'").fetchone():
            return 0, 0, False, []
        batches, size = db.execute('''SELECT count(*),coalesce(sum(length(outbox)),0) FROM cloud_log
            WHERE space=? AND outbox IS NOT NULL''', (space,)).fetchone()
        row = db.execute('SELECT delayed FROM cloud_state WHERE space=?', (space,)).fetchone()
        conflicts = db.execute('''SELECT id,created,label FROM cloud_history
            WHERE space=? AND label LIKE '备注冲突%' ORDER BY id DESC''', (space,)).fetchall()
        return batches, size, bool(row and row[0]), conflicts


def conflict_values(db, space, version):
    row = db.execute("""SELECT data FROM cloud_history WHERE space=? AND id=?
                        AND label LIKE '备注冲突%'""", (space,version)).fetchone()
    if not row:
        raise ValueError('冲突副本已过期，请刷新状态。')
    return unpack(row[0])


def conflict_notes(database, space, version):
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        notes = []
        for key, alternate in conflict_values(db,space,version).items():
            if key[0] == 'note':
                current = db.execute('SELECT note FROM files WHERE path=? AND missing=0', (key[1],)).fetchone()
                notes.append((key[1], current[0] if current else None, alternate))
        return sorted(notes)


class Journal:
    def __init__(self, library, config):
        self.library, self.config = library, config
        self.db = library.db
        self.space = config['space']
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS cloud_state(space TEXT PRIMARY KEY, clock INTEGER, items BLOB, baseline BLOB,
                delayed INTEGER, native TEXT);
            CREATE TABLE IF NOT EXISTS cloud_log(space TEXT, name TEXT, outbox BLOB, PRIMARY KEY(space,name));
            CREATE TABLE IF NOT EXISTS cloud_archive(space TEXT, names BLOB);
            CREATE TABLE IF NOT EXISTS cloud_moves(space TEXT, old TEXT, destination TEXT, stamp TEXT,
                PRIMARY KEY(space,old));
            CREATE TABLE IF NOT EXISTS cloud_history(id INTEGER PRIMARY KEY, space TEXT, created TEXT,
                label TEXT, data BLOB);
        ''')
        self.device = library.option('cloud_device')
        if not self.device:
            self.device = uuid.uuid4().hex
            library.configure('cloud_device',self.device)

    def load(self):
        row = self.db.execute('SELECT * FROM cloud_state WHERE space=?',(self.space,)).fetchone()
        if row:
            self.clock, self.items, self.base = row['clock'], unpack(row['items']), unpack(row['baseline'])
            self.delayed, self.native = row['delayed'], json.loads(row['native'])
        else:
            self.clock, self.items, self.base, self.delayed, self.native = 0, {}, {}, False, {}

    def save(self):
        self.db.execute('INSERT OR REPLACE INTO cloud_state VALUES(?,?,?,?,?,?)',
                        (self.space,self.clock,pack(self.items),pack(self.base),self.delayed,json.dumps(self.native)))

    def history(self, label, data):
        self.db.execute('INSERT INTO cloud_history(space,created,label,data) VALUES(?,?,?,?)',
                        (self.space,time.strftime('%Y-%m-%d %H:%M:%S'),label,pack(data)))
        self.db.execute('''DELETE FROM cloud_history WHERE space=? AND id NOT IN
            (SELECT id FROM cloud_history WHERE space=? ORDER BY id DESC LIMIT 30)''',(self.space,self.space))

    def resolve_note(self, version, note, replacement):
        path, current, alternate = note
        key = ('note',path)
        if current is None or not isinstance(replacement,str) or replacement == current:
            raise ValueError('没有可保存的备注变更。')
        # Leave room for the parent batch name in the next sync record.
        if len(encode([[list(key),replacement or None,'0' * 122]])) > MAX_BYTES:
            raise ValueError('合并后的备注超过单条同步上限，请缩短。')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            saved = conflict_values(self.db,self.space,version)
            if key not in saved or saved[key] != alternate:
                raise ValueError('冲突副本已改变，请重新对照。')
            updated = self.db.execute('UPDATE files SET note=? WHERE path=? AND missing=0 AND note=?',
                                      (replacement,path,current))
            if not updated.rowcount:
                raise ValueError('文件或当前备注已改变，请重新对照。')
            self.history('备注冲突 · 合并前 · 1 项', {key:current or None})
        return '已更新一条备注，合并前的文字已保存在同步历史'

    def capture(self):
        actual = snapshot(self.library,self.config)
        changes = [[list(key),actual.get(key),self.items.get(key,[''])[0]]
                   for key in sorted(actual.keys() | self.base.keys())
                   if enabled(key,self.config) and self.base.get(key) != actual.get(key)]
        if not changes:
            return False
        moves = dict(self.db.execute('SELECT old,destination FROM file_moves'))
        if moves:
            for change in changes:
                key,value,parent = change
                if key[0] in ('star','note','link') and value is None and key[1] in moves:
                    change[2] = 'move:' + encode([parent,moves[key[1]]]).decode()
            self.db.execute('DELETE FROM file_moves')
        if self.clock:
            self.history('本机变更前 · %d 项' % len(changes), self.base)
        else:
            self.history('首次同步 · %d 项' % len(changes), actual)
        # A receiver may apply the first batch before it has received all links.
        changes.sort(key=lambda change: change[0][0] != 'tag')
        for block, content in split_batches(changes):
            self.clock += 1
            name = 'qy1-%015d-%s-%s.json' % (self.clock,self.device,hashlib.sha256(content).hexdigest())
            for key,value,parent in block:
                self.items[tuple(key)] = [name,value]
            self.db.execute('INSERT INTO cloud_log VALUES(?,?,?)',(self.space,name,content))
        self.base = {**{key:value for key,value in self.base.items() if not enabled(key,self.config)}, **actual}
        return True

    def prepare(self):
        with self.db:
            self.db.execute('BEGIN')
            self.load()
            if self.capture():
                self.save()
        return self.delayed or any(key[0] in OPTIONAL and enabled(key,self.config) and
                                   self.base.get(key) != pair[1] for key,pair in self.items.items())

    def exchange(self, store, stop):
        names = store.names()
        seen = set()
        for blob, in self.db.execute('SELECT names FROM cloud_archive WHERE space=?',(self.space,)):
            seen.update(zlib.decompress(blob).decode().splitlines())
        sent = 0
        logs = self.db.execute('SELECT name,outbox IS NOT NULL FROM cloud_log WHERE space=? ORDER BY name',
                               (self.space,)).fetchall()
        for name, pending in logs:
            if stop():
                raise InterruptedError('已暂停同步')
            seen.add(name)
            if pending:
                content = self.db.execute('SELECT outbox FROM cloud_log WHERE space=? AND name=?',
                                          (self.space,name)).fetchone()[0]
                if name not in names:
                    store.write(name,content)
                else:
                    decode_batch(name,store.read(name))
                with self.db:
                    self.db.execute('UPDATE cloud_log SET outbox=NULL WHERE space=? AND name=?',(self.space,name))
                sent += 1
        if len(seen)>=512:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                batch = [row[0] for row in self.db.execute(
                    'SELECT name FROM cloud_log WHERE space=? AND outbox IS NULL ORDER BY name LIMIT 512',(self.space,))]
                if len(batch)==512:
                    self.db.execute('INSERT INTO cloud_archive VALUES(?,?)',(self.space,zlib.compress('\n'.join(batch).encode())))
                    self.db.executemany('DELETE FROM cloud_log WHERE space=? AND name=?',((self.space,name) for name in batch))
        incoming = []
        size = 0
        for name in sorted(names - seen):
            if stop():
                raise InterruptedError('已暂停同步')
            content = store.read(name)
            incoming.append((name,decode_batch(name,content)))
            size += len(content)
            if size >= MAX_BYTES or len(incoming) >= 100:
                break
        return sent,incoming

    def receive(self, incoming, native=None):
        with self.db:
            self.db.execute('BEGIN')
            self.load()
            self.capture()
            conflicts = {}
            for name, changes in incoming:
                if not self.db.execute('INSERT OR IGNORE INTO cloud_log VALUES(?,?,NULL)',(self.space,name)).rowcount:
                    continue
                self.clock = max(self.clock, int(FILENAME.fullmatch(name)[1]))
                for raw,value,parent in changes:
                    key = tuple(raw)
                    stamp, old = self.items.get(key, ('',None))
                    if parent.startswith('move:') and value is None and key[0] in ('star','note','link'):
                        parent,destination = json.loads(parent[5:])
                        if not isinstance(parent,str) or not valid_path(destination):
                            raise ValueError('同步改名记录无效')
                        if stamp < name:
                            self.db.execute('INSERT OR REPLACE INTO cloud_moves VALUES(?,?,?,?)',
                                            (self.space,key[1],destination,name))
                    if key[0]=='note' and stamp and stamp != parent and old != value:
                        conflicts[key] = old if stamp < name else value
                    if stamp < name:
                        self.items[key] = [name,value]
            actual = snapshot(self.library,self.config)
            desired = {key:pair[1] for key,pair in self.items.items() if pair[1] is not None and enabled(key,self.config)}
            if native:
                changes, self.native = native
                for path, tag, add in changes:
                    key = ('link',path,tag)
                    if add:
                        desired.setdefault(('tag',tag),['','blue',''])
                        desired[key] = True
                    else:
                        desired.pop(key,None)
            self.db.execute('''DELETE FROM cloud_moves WHERE space=? AND EXISTS
                (SELECT 1 FROM files WHERE path=destination AND missing=0)''',(self.space,))
            waiting = dict(self.db.execute('SELECT old,stamp FROM cloud_moves WHERE space=?',(self.space,)))
            deferred = False
            if waiting:
                for key in actual.keys() - desired.keys():
                    if key[0] in ('link','star','note') and self.items.get(key,[''])[0] == waiting.get(key[1]):
                        desired[key] = actual[key]
                        deferred = True
            if actual != desired and (incoming or native):
                self.history('接收变更前 · %d 批' % len(incoming),actual)
            if conflicts:
                self.history('备注冲突 · %d 项' % len(conflicts),conflicts)
            self.delayed = materialize(self.library,actual,desired,self.config) or deferred
            after = snapshot(self.library,self.config)
            if native:
                self.base = actual
                self.capture()
            self.base = {**{key:value for key,value in self.base.items() if not enabled(key,self.config)}, **after}
            self.save()
        return len(conflicts)

    def restore(self, version):
        with self.db:
            self.db.execute('BEGIN')
            row = self.db.execute('SELECT label,data FROM cloud_history WHERE id=? AND space=?',
                                  (version,self.space)).fetchone()
            if not row:
                raise ValueError('该版本已过期。')
            actual = snapshot(self.library,self.config)
            desired = unpack(row['data'])
            if row['label'].startswith('备注冲突'):
                desired = {**actual, **desired}
                desired = {key:value for key,value in desired.items() if value is not None}
            self.history('恢复前备份',actual)
            materialize(self.library,actual,desired,self.config)
