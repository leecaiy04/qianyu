"""Optional password verification for the HTTPS token page."""
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sys
import time


def derive(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 600000)


def enroll(username, destination):
    password = getpass.getpass('设置登录密码: ')
    if not password or password != getpass.getpass('确认密码: '):
        raise SystemExit('两次输入不一致或密码为空')
    salt = secrets.token_bytes(16)
    record = dict(username=username, salt=salt.hex(), digest=derive(password,salt).hex())
    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump(record, f)


class Login:
    def __init__(self, path):
        record = json.loads(Path(path).read_text())
        self.username = record['username'].encode()
        self.salt = bytes.fromhex(record['salt'])
        self.digest = bytes.fromhex(record['digest'])
        self.failures = []

    def verify(self, data):
        now = time.monotonic()
        self.failures = [t for t in self.failures if now-t < 60]
        if len(self.failures) >= 5:
            return 429
        try:
            fields = json.loads(data)
            user, password = fields['username'], fields['password']
            if not isinstance(user,str) or not isinstance(password,str):
                return 400
            valid = hmac.compare_digest(derive(password,self.salt), self.digest)
            if hmac.compare_digest(user.encode(), self.username) and valid:
                self.failures.clear()
                return 200
        except (ValueError, KeyError, TypeError, RecursionError):
            return 400
        self.failures.append(now)
        return 401


PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>签屿 MCP · 获取令牌</title>
<style>
body{font:16px/1.6 system-ui,sans-serif;color:#183039;background:#f6f8f9;margin:0}
main{max-width:420px;margin:8vh auto;padding:24px}
h1{font-size:26px}p{color:#49606b}label{display:block;font-weight:600}
input,button,textarea{box-sizing:border-box;width:100%;padding:11px;margin:5px 0 17px;
 font:inherit;border-radius:6px;border:1px solid #93a6ae;background:white}
button{cursor:pointer;background:#006654;color:white;border:none;font-weight:600}
button:disabled{opacity:.6}textarea{font:16px/1.6 monospace;resize:none}
#msg{color:#99320c}hr{border:0;border-top:1px solid #cfdbdf}
</style>
<main><h1>签屿 MCP</h1>
<form method="post" autocomplete="off">
<label>账号<input id="user" autocomplete="username" required></label>
<label>密码<input id="pw" type="password" autocomplete="current-password" required></label>
<button id="submitBtn">验证并获取令牌</button></form>
<section hidden><label>访问令牌<textarea readonly rows="4"></textarea></label>
<button id="copyBtn">复制令牌</button><button id="clearBtn">清除并返回</button></section>
<div role="status" id="msg"></div><hr>
<p>在签屿「模型与 MCP 设置」中，将当前网址填入「MCP HTTP 端点」，令牌填入「MCP 密钥（本次）」。</p>
</main>
<script nonce="NONCE">
const el=s=>document.querySelector(s), form=el('form'), result=el('section'),
  field=el('textarea'), msg=el('#msg'), submit=el('#submitBtn');
let timer;
function clearPage(){
  clearTimeout(timer); field.value=''; form.reset(); result.hidden=true;
  form.hidden=false; msg.textContent=''; el('#copyBtn').textContent='复制令牌';
}
window.addEventListener('pagehide',clearPage);
el('#clearBtn').onclick=clearPage;
el('#copyBtn').onclick=async()=>{
  try{await navigator.clipboard.writeText(field.value); el('#copyBtn').textContent='已复制'}
  catch{field.select();msg.textContent='请手动复制选中的令牌'}
};
form.onsubmit=async e=>{
  e.preventDefault(); submit.disabled=true; msg.textContent='';
  try{
    const response=await fetch('/mcp',{method:'POST',redirect:'error',cache:'no-store',
      headers:{'Content-Type':'application/json','X-Qianyu-Login':'1'},
      body:JSON.stringify({username:el('#user').value,password:el('#pw').value})});
    if(!response.ok){
      msg.textContent=response.status===429?'尝试次数过多，请一分钟后重试':
        response.status===401?'账号或密码错误':'暂时无法验证，请重试'; return;
    }
    field.value=(await response.json()).token; form.reset(); form.hidden=true;
    result.hidden=false; timer=setTimeout(clearPage,60000);
    msg.textContent='页面将在 60 秒后清除令牌。';
  }catch{msg.textContent='连接失败，请重试'}
  finally{el('#pw').value='';submit.disabled=false}
};
</script></html>"""


if __name__ == '__main__':
    enroll(*sys.argv[1:])
