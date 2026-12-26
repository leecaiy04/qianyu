"""Folder-local suggestions and confirmed rules. Only use names, never file bodies."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata

from prepare_import import validate_plan


FORMAT = 'qianyu-taxonomy-1'
PROFILE = 'taxonomy.json'
SOURCES = ('directory', 'filename', 'path', 'extension')
SEPARATOR = re.compile(r'[\s_.\-，、,()（）【】\[\]·]+')
NOISE = {'新建文件夹', '未命名', '副本', '文件夹', '文件', '资料', '附件', '其他',
         '扫描件', '备份', '照片', '图片', '文档', 'img', 'dsc', 'scan', 'copy'}


def norm(value):
    return unicodedata.normalize('NFKC', value).casefold()


def checked_rules(rules, limit=64):
    if not isinstance(rules, list) or len(rules)>limit:
        raise ValueError('请提供最多 %d 条目录分类规则' % limit)
    result = []
    for rule in rules:
        if (not isinstance(rule,dict) or not {'category','name'} <= set(rule) or
                set(rule)-{'category','name','keyword','source'} or
                any(not isinstance(v,str) or not v or v.strip()!=v or len(v)>80 or
                    any(not c.isprintable() for c in v) for v in rule.values())):
            raise ValueError('规则需要分类 category、标签 name，可指定关键词 keyword 和来源 source')
        source = rule.get('source','path')
        keyword = rule.get('keyword',rule['name'])
        if source not in SOURCES or '/' in keyword or '\\' in keyword:
            raise ValueError('请指定单个目录名、文件名关键词或扩展名')
        result.append(dict(name=rule['name'],category=rule['category'],keyword=keyword,source=source))
    validate_plan(dict(format='qianyu-plan-1', folders=[],files=[],tags=[
        dict(name=r['name'],category=r['category'],aliases='',color='purple') for r in result]))
    return result


def terms(text, clues):
    text = unicodedata.normalize('NFKC',text)
    for _,_,_,word in clues(text):
        text = text.replace(word,' ')
    for word in SEPARATOR.split(text):
        word = re.sub(r'^\d+|[0-9]+$', '', word)
        if (2<=len(word)<=20 and word.isalnum() and not word.isnumeric()
                and norm(word) not in NOISE and not re.fullmatch(r'[a-fA-F0-9]{8,}',word)):
            yield word


def discover(paths, clues, custom):
    """Use repeated local names and meaningful subdivisions, not a global vocabulary."""
    directories, filenames, extensions = Counter(),Counter(),Counter()
    for path in paths:
        *parents, leaf = path.split('/')
        stem = Path(leaf).stem
        suffix = Path(leaf).suffix[1:].lower()
        if suffix.isalnum() and 1<len(suffix)<=8 and not suffix.isnumeric():
            extensions[suffix] += 1
        directories.update(sorted({word for part in parents for word in terms(part,clues)}))
        filenames.update(sorted(set(terms(stem,clues))))
    rules = list(custom)
    taken = {norm(r[k]) for r in rules for k in ('keyword','name')}
    for counts, source, category in ((directories,'directory','目录/主题'),
                                     (filenames,'filename','文件名/主题'),
                                     (extensions,'extension','文件/格式')):
        candidates = counts.most_common(16)
        endings = Counter()
        if source!='extension':
            for word,_ in candidates:
                if re.fullmatch(r'[\u3400-\u9fff]{3,20}',word):
                    endings.update(word[-size:] for size in range(2,min(len(word),6)))
        for word,count in candidates:
            if source=='filename' and count<2:
                continue
            if source=='directory' and count<2 and len(counts)<2:
                continue
            if source=='extension' and len(extensions)<2:
                continue
            if norm(word) in taken:
                continue
            taken.add(norm(word))
            # For example, 青山校区 and 南湖校区 suggest a local 校区 category.
            shared = max((s for s,n in endings.items() if n>=2 and word.endswith(s)),
                         key=len,default=None)
            rules.append(dict(name=word.upper() if source=='extension' else word,
                              keyword=word,source=source,category=shared or category))
    return rules


def matches(path,rules):
    if not rules:
        return []
    parts = norm(path).split('/')
    leaf = Path(parts[-1])
    fields = dict(directory='/'.join(parts[:-1]),filename=leaf.stem,
                  path='/'.join(parts[:-1]+[leaf.stem]),extension=leaf.suffix[1:])
    hits = []
    for rule in rules:
        source,keyword = rule['source'],norm(rule['keyword'])
        if (keyword==fields[source] if source=='extension' else keyword in fields[source]):
            hits.append(dict(name=rule['name'],category=rule['category'],color='purple'))
    return hits


def read_config(path, limit):
    if not os.path.lexists(path):
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>limit:
        raise ValueError('目录方案文件不是独立普通文件或超过大小限制')
    with path.open('rb') as stream:
        if not os.path.samestat(info,os.fstat(stream.fileno())):
            raise ValueError('目录方案已变化')
        data = stream.read(limit+1)
    if len(data)>limit:
        raise ValueError('目录方案过大')
    return data


def load(metadata):
    raw = read_config(metadata/PROFILE,256*1024)
    if raw is None:
        if os.path.lexists(metadata/'plan.json'):
            raise ValueError('已有独立 plan.json，缺少对应的分类方案，保留原计划')
        return None, None, None
    return decode(raw,read_config(metadata/'plan.json',16*1024*1024))


def decode(raw, data):
    if len(raw)>256*1024:
        raise ValueError('目录方案过大')
    profile = json.loads(raw)
    if (not isinstance(profile,dict) or profile.get('format')!=FORMAT or
            set(profile)!={'format','approved','exclude','rules','planHash'}):
        raise ValueError('目录分类方案格式错误')
    for key in ('approved','exclude'):
        if (not isinstance(profile[key],list) or
                not all(isinstance(v,str) and v and v.isprintable() for v in profile[key])):
            raise ValueError('目录分类或排除项格式错误')
    profile['rules'] = checked_rules(profile['rules'],112)
    if data is None or hashlib.sha256(data).hexdigest()!=profile['planHash']:
        raise ValueError('原贴标计划已移动或被编辑，已停止补标并保留现场')
    plan = json.loads(data)
    validate_plan(plan)
    if plan['folders']:
        raise ValueError('只可补充由本工具生成的逐文件计划')
    return profile, plan, raw


def encode(payload,settings):
    data = json.dumps(dict(settings,format=FORMAT,planHash=hashlib.sha256(payload).hexdigest()),
                      ensure_ascii=False,indent=2).encode()
    if len(data)>256*1024:
        raise ValueError('分类方案超过 256 KiB')
    return data


def save(metadata, payload, settings, previous, check):
    """Stage both files. Never replace unowned plans or silently lose a concurrent edit."""
    data = encode(payload,settings)
    plan, config = metadata/'plan.json', metadata/PROFILE
    staged = []
    def stage(content):
        with tempfile.NamedTemporaryFile(dir=str(metadata),delete=False) as f:
            staged.append(Path(f.name))
            f.write(content)
        return staged[-1]
    try:
        new_plan, new_config = stage(payload), stage(data)
        check()
        if previous is None:
            os.link(new_plan,plan)
            try:
                os.link(new_config,config)
            except OSError:
                if new_plan.samefile(plan):
                    plan.unlink()
                raise
        else:
            if read_config(config,256*1024)!=previous:
                raise ValueError('分类方案已变化，请重新预览')
            old_data = read_config(plan,16*1024*1024)
            if old_data is None or hashlib.sha256(old_data).hexdigest()!=json.loads(previous)['planHash']:
                raise ValueError('原贴标计划已变化，请重新预览')
            backup = stage(old_data)
            check()
            os.replace(new_plan,plan)
            try:
                os.replace(new_config,config)
            except OSError:
                os.replace(backup,plan)
                raise
    finally:
        for p in staged:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
