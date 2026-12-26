"""MCP form elicitation and bounded, single-file text classification."""
import json
import os
from pathlib import Path
import secrets
import stat
import time
from queue import Empty, Queue
from threading import Lock


class Prompts:
    def __init__(self):
        self.pending = {}
        self.lock = Lock()

    def answer(self, obj):
        if not isinstance(obj,dict) or 'method' in obj or not isinstance(obj.get('id'),str):
            return False
        with self.lock:
            wait = self.pending.pop(obj['id'],None)
        if wait is not None:
            result = obj.get('result')
            wait.put(obj.get('jsonrpc') == '2.0' and 'error' not in obj and
                     isinstance(result,dict) and result.get('action') == 'accept' and
                     isinstance(result.get('content'),dict) and result['content'].get('approve') is True)
            return True
        return False

    def ask(self, send, message, seconds):
        key = secrets.token_hex(24)
        queue = Queue()
        schema = dict(type='object', required=['approve'], properties=dict(
            approve=dict(type='boolean',title='同意本次操作',default=False)))
        payload = dict(jsonrpc='2.0',id=key,method='elicitation/create',
                       params=dict(message=message,requestedSchema=schema))
        with self.lock:
            self.pending[key] = queue
        deadline = time.monotonic()+seconds
        try:
            send(payload)
            return queue.get(timeout=max(0,deadline-time.monotonic())) and time.monotonic()<deadline
        except Empty:
            return False
        finally:
            with self.lock:
                self.pending.pop(key,None)


def text_tags(root, path, expected, ask, selected, exclude):
    from archive_tags import clues, SINGLE
    result = dict(path=path,read=False,tags={})
    parts = Path(path).parts
    if (os.name != 'posix' or Path(path).suffix.lower() not in {'.txt','.md','.csv','.rst'}
            or not ask):
        return result
    start = time.monotonic()
    label = json.dumps(str(root.name + '/' + path),ensure_ascii=False)
    if (not ask('仅本次读取 %s 的前 4096 字节以提取标签？不返回原文，10 秒无回复拒绝。' % label,10)
            or time.monotonic()-start>=10):
        return result
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(root,flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part,flags | os.O_DIRECTORY,dir_fd=parent)
            os.close(parent)
            parent = child
            try:
                os.stat('.qianyu',dir_fd=parent,follow_symlinks=False)
                return result
            except FileNotFoundError:
                pass
        fd = os.open(parts[-1],flags | os.O_NONBLOCK,dir_fd=parent)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    (str(info.st_dev),str(info.st_ino),info.st_size,info.st_mtime_ns) != expected
                    or time.monotonic()-start >= 10):
                return result
            data = os.read(fd,4096)
        finally:
            os.close(fd)
    finally:
        os.close(parent)
    result['read'] = True
    # Never cache document text in the filename LRU.
    hits = clues.__wrapped__(data.decode('utf-8',errors='ignore'))
    for category,color,name,_ in hits:
        if category in selected and name not in exclude and category not in SINGLE:
            result['tags'][name] = dict(name=name,category=category,color=color,aliases='')
    return result
