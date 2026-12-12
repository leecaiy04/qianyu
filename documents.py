from collections import defaultdict
import hashlib
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from threading import Timer
from xml.etree import ElementTree
import zipfile


TEXT = {'.txt','.md','.log','.csv','.json','.yaml','.ini','.py','.xml','.rst','.sql','.html'}
OFFICE = {'.docx','.xlsx','.pptx','.odt','.ods','.odp','.wps','.et','.dps','.ofd'}
COMMANDS = {'.doc':'antiword', '.xls':'xls2csv', '.pdf':'pdftotext', '.wps':'antiword', '.et':'xls2csv'}
LIMIT = 100000
SUPPORTED = TEXT | OFFICE | set(COMMANDS)


def available_path(root, row, explicit=False):
    path = root / row['path']
    if row['missing'] or root not in path.parents or not path.is_file() or path.resolve() != path:
        raise OSError('文件已移动或不可用，请刷新资料库。')
    if not explicit and (path.suffix.lower()=='.nextcloud' or (sys.platform=='win32' and
            path.stat().st_file_attributes & (0x1000 | 0x40000 | 0x400000))):
        raise OSError('云端占位文件，请先在本机下载。')
    return path


def decode(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf16', errors='replace')
    try:
        return data.decode('utf-8-sig')
    except UnicodeError:
        return data.decode('gb18030', errors='replace')


def command_text(args, seconds=10):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0) as process:
        timer = Timer(seconds, process.kill)
        timer.start()
        try:
            output = process.stdout.read(LIMIT * 4)
            if len(output) == LIMIT * 4:
                process.kill()
            process.wait()
        finally:
            timer.cancel()
    if process.returncode and len(output) < LIMIT * 4:
        raise ValueError('文本提取失败，请检查文件格式和本机工具。')
    return decode(output)[:LIMIT].strip()


def recognize(path):
    tool = shutil.which('tesseract')
    if not tool:
        raise ValueError('未找到本机 Tesseract，请安装并配置中文或英文语言包。')
    if path.suffix.lower() not in ('.png','.jpg','.jpeg','.bmp','.tif','.tiff','.webp') or path.stat().st_size > 24000000:
        raise ValueError('请选择 24 MB 以内的常用位图。')
    return command_text([tool, str(path), 'stdout', '-l', 'chi_sim+eng'], 25)


def office_text(path, limit):
    parts, length, budget = [], 0, 12000000
    with zipfile.ZipFile(path) as archive:
        for entry in archive.infolist():
            name = entry.filename.lower()
            if not (name in ('word/document.xml','content.xml','xl/sharedstrings.xml') or
                    re.fullmatch(r'xl/worksheets/sheet\d+\.xml|ppt/slides/slide\d+\.xml|.*/pages/[^/]+/content\.xml',name)):
                continue
            budget -= entry.file_size
            if budget < 0:
                break
            data = archive.read(entry)
            if b'<!' in data or b'\0' in data:
                continue
            root = ElementTree.fromstring(data)
            for node in root.iter():
                kind = node.tag.rsplit('}',1)[-1]
                if kind in ('p','si','is','TextCode'):
                    text = ''.join(node.itertext()).strip()
                elif kind == 'c' and node.get('t') not in ('s','inlineStr'):
                    text = next((child.text or '' for child in node if child.tag.endswith('}v')), '')
                else:
                    continue
                if text:
                    parts.append(text)
                    length += len(text) + 1
                    if length >= limit:
                        return '\n'.join(parts)[:limit]
    return '\n'.join(parts)


def extract(path, limit=LIMIT):
    ext = path.suffix.lower()
    if ext in TEXT:
        with path.open('rb') as source:
            return decode(source.read(limit * 4))[:limit]
    if path.stat().st_size > 48000000:
        return ''
    if ext in OFFICE and zipfile.is_zipfile(path):
        return office_text(path, limit)
    tool = shutil.which(COMMANDS[ext]) if ext in COMMANDS else None
    if tool:
        args = ['-enc','UTF-8','-l','100',str(path),'-'] if ext == '.pdf' else [str(path)]
        return command_text([tool, *args])[:limit]
    return ''


def index_documents(root, database, stop, progress):
    done = skipped = 0
    db = sqlite3.connect(str(database))
    try:
        candidates = db.execute('''SELECT id,path,modified,size FROM files WHERE missing=0
                                   AND id NOT IN (SELECT file FROM documents)''').fetchall()
        batch = []
        for position, (key, name, modified, size) in enumerate(candidates):
            if stop():
                break
            if position % 50 == 0:
                progress('正文索引 %d / %d' % (position,len(candidates)))
            if Path(name).suffix.lower() not in SUPPORTED:
                continue
            try:
                path = available_path(root, {'path':name, 'missing':False})
                text = extract(path)
                info = path.stat()
                if not text or (info.st_mtime_ns, info.st_size) != (modified, size):
                    skipped += 1
                    continue
                batch.append((key, text.casefold(), key, name, modified, size))
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, ElementTree.ParseError, subprocess.TimeoutExpired):
                skipped += 1
                continue
            if len(batch) >= 20:
                write_index(db, batch)
                done += len(batch)
                batch.clear()
        write_index(db, batch)
        return '新增正文 %d 份，未提取 %d 份' % (done + len(batch), skipped)
    finally:
        db.close()


def write_index(db, batch):
    with db:
        db.executemany('''INSERT OR REPLACE INTO documents SELECT ?,? FROM files
                          WHERE id=? AND path=? AND modified=? AND size=? AND missing=0''', batch)


def clear_documents(database):
    db = sqlite3.connect(str(database))
    try:
        with db:
            db.execute('DELETE FROM documents')
    finally:
        db.close()
    return '已清空正文索引'


def search_documents(database, words, stop):
    db = sqlite3.connect(str(database))
    try:
        db.set_progress_handler(lambda: int(stop()), 100)
        if len(words) > 64:
            raise ValueError('一次最多检索 64 个关键词。')
        clauses = ' OR '.join('instr(body,?)>0' for word in words)
        return {key: {word for word in words if word not in body} for key,body in
                db.execute('SELECT file,body FROM documents WHERE ' + clauses, words)}
    finally:
        db.close()


def duplicates(root, rows, stop, progress):
    sizes = defaultdict(list)
    for row in rows:
        if not row['missing'] and row['size']:
            sizes[row['size']].append(row)
    candidates = [row for group in sizes.values() if len(group)>1 for row in group]
    groups = defaultdict(list)
    for position, row in enumerate(candidates):
        if stop():
            return []
        if position % 20 == 0:
            progress('同大小文件校验 %d / %d' % (position, len(candidates)))
        try:
            path = available_path(root, row)
            digest = hashlib.sha256()
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(512*1024), b''):
                    if stop():
                        return []
                    digest.update(chunk)
            info = path.stat()
            if (info.st_size, info.st_mtime_ns) == (row['size'],row['modified']):
                groups[digest.digest()].append(row['id'])
        except OSError:
            continue
    return [group for group in groups.values() if len(group)>1]
