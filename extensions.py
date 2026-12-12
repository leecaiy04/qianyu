import json
import os
from pathlib import Path
import sys
import uuid

from library import Library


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
