import json
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import sys
import uuid

from library import Library


def rank_tags(database, row, tags, stop, body=None):
    with closing(sqlite3.connect(str(database))) as db:
        if body is None:
            cached = db.execute('SELECT substr(body,1,8192) FROM documents WHERE file=?', (row['id'],)).fetchone()
            body = cached[0] if cached else ''
        db.set_progress_handler(lambda: int(stop()), 1000)
        return tag_ranker(db,tags,stop)(row,body)


def tag_ranker(db, tags, stop):
    clues = {key:[word.strip().casefold() for word in [tag['name']] +
                  re.split(r'[,，、;；\n]+',tag['aliases']) if word.strip()]
             for key,tag in tags.items()}

    @lru_cache(maxsize=64)
    def folder_counts(folder):
        prefix = '' if folder == '.' else folder + '/'
        # The current file's own tags are excluded from candidates below.
        return Counter(key for key, in db.execute('''SELECT links.tag FROM files JOIN links ON files.id=links.file
                WHERE files.path>=? AND files.path<? AND files.missing=0
                AND instr(substr(files.path,length(?)+1),'/')=0 LIMIT 1200''',
                (prefix, prefix[:-1]+'0' if prefix else chr(0x10ffff), prefix)))

    def rank(row,body):
        path = Path(row['path'])
        folder = path.parent.as_posix()
        return score_tags(row,body,path,folder,clues,folder_counts(folder),stop)
    return rank


def score_tags(row,body,path,folder,clues,history,stop):
    fields = [(path.stem.casefold(),10,'文件名'), (folder.casefold(),6,'目录'),
              (row['note'].casefold(),7,'备注'), (body.casefold(),4,'正文')]
    ranked = []
    for key, words in clues.items():
        if stop():
            return []
        if key in row['tags']:
            continue
        score, reasons = 0, []
        for source, weight, reason in fields:
            match = next((word for word in words if word in source), None)
            if match:
                score += weight
                reasons.append(reason + '：' + match)
        if history[key] >= 2:
            score += min(5, history[key])
            reasons.append('同目录 %d 个文件使用' % history[key])
        ranked.append((key,score,'；'.join(reasons)))
    return sorted(ranked,key=lambda item: -item[1])


def publish(root, directory, device, stop):
    folder = Path(directory).resolve()
    if folder == root or root in folder.parents:
        raise ValueError('请使用资料库之外的共享目录。')
    destination = folder / ('qianyu-' + device + '.json')
    temporary = folder / ('.' + uuid.uuid4().hex + '.tmp')
    library = Library(root)
    try:
        library.backup(temporary)
        if not stop():
            os.replace(temporary, destination)
        return '已发布到 ' + str(destination)
    finally:
        library.db.close()
        if temporary.exists():
            temporary.unlink()


def windows_menu(enabled):
    import winreg

    key = r'Software\Classes\Directory\shell\Qianyu'
    if enabled:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,key) as entry:
            winreg.SetValueEx(entry,'',0,winreg.REG_SZ,'用签屿打开资料库')
            winreg.SetValueEx(entry,'Icon',0,winreg.REG_SZ,sys.executable)
            with winreg.CreateKey(entry,'command') as command:
                winreg.SetValueEx(command,'',0,winreg.REG_SZ,'"%s" "%%1"' % sys.executable)
    else:
        for path in (key + r'\command', key):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER,path)
            except FileNotFoundError:
                pass


def local_model(model, instruction, content, stop):
    from http.client import HTTPConnection

    if not model or 'cloud' in model.casefold() or '/' in model or '\\' in model:
        raise ValueError('请指定本机已有的离线模型。')

    def request(endpoint, body):
        connection = HTTPConnection('127.0.0.1',11434,timeout=60)
        try:
            connection.request('POST', '/api/' + endpoint, json.dumps(body).encode(),
                               {'Content-Type':'application/json'})
            reply = connection.getresponse()
            if reply.status != 200:
                raise ValueError('请检查本机 Ollama 服务和模型名称。')
            return json.loads(reply.read(2000000))
        finally:
            connection.close()

    info = request('show', {'model':model})
    if info.get('remote_model') or info.get('remote_host') or not info.get('model_info',{}).get('general.architecture'):
        raise ValueError('无法确认模型位于本机，未发送内容。')
    if stop():
        return {}
    reply = request('generate', dict(model=model,system=instruction,prompt=content,format='json',stream=False,
                                     keep_alive=0,options=dict(temperature=0,num_predict=384,num_ctx=4096)))
    result = json.loads(reply['response'])
    if not isinstance(result,dict):
        raise ValueError('模型未返回有效结果。')
    return result
