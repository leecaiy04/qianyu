"""Offline classification of Qianyu relative paths. Never open document bodies."""
import json
import re
import tempfile
import unicodedata
from collections import Counter
from datetime import date
from functools import lru_cache
from pathlib import Path

from library import scan, scan_scopes
from prepare_import import validate_plan

GROUPS = {
    '项目/阶段': ('blue', {
        '可研': '可行性研究|可研', '初步设计': '初步设计|初设',
        '项目建议书': '项目建议书', '施工图': '施工图', '招投标': '招标|投标',
        '竣工验收': '竣工验收', '立项': '立项'}),
    '项目/资金': ('green', {
        '中央预算内': '中央预算内|中央预算内投资', '两重': '两重(?!复)|国家重大战略实施和重点领域安全能力建设',
        '专项债': '专项债', '超长期特别国债': '超长期特别国债', '地方配套': '地方配套'}),
    '业务/事项': ('purple', {
        '要素支付': '要素支付', '资金支付': '资金支付|资金拨付|拨款申请',
        '概算': '概算', '决算': '决算', '审计': '审计', '征地拆迁': '征地|拆迁'}),
    '材料/文种': ('orange', {
        '批复': '批复', '请示': '请示', '合同': '合同|协议书', '通知': '通知',
        '会议纪要': '会议纪要', '台账': '台账|台帐', '申报材料': '申报材料|申报书',
        '实施方案': '实施方案', '评审意见': '评审意见|审查意见'}),
    '版本/稿件': ('red', {
        '定稿': '(?<!未)(?<!非)(?<!待)定稿|最终版|终稿|正式稿',
        '送审稿': '送审稿|送审版', '征求意见稿': '征求意见稿|征求意见版',
        '报批稿': '报批稿|报批版', '修订稿': '修订稿|修改稿|修订版', '初稿': '初稿|草稿'}),
}
RULES = [(group, color, name, re.compile(pattern))
         for group, (color, terms) in GROUPS.items() for name, pattern in terms.items()]
DAY = re.compile(r'(?<!\d)((?:19|20)\d\d)(?:(\d\d)(\d\d)|年(\d{1,2})月(\d{1,2})日?|'
                 r'[-._/](\d{1,2})[-._/](\d{1,2}))(?!\d)')
VERSION = re.compile(r'(?:v(?:er(?:sion)?)?\.?\s*|版本\s*)(\d{1,4}(?:\.\d{1,4}){0,3})'
                     r'(?![a-z0-9]|\.\d)|第(\d{1,4})版', re.I)
SINGLE = {'时间', '版本/稿件', '版本/编号'}


@lru_cache(maxsize=2048)
def clues(part):
    text = unicodedata.normalize('NFKC', part)
    hits = [(group, color, name, match.group())
            for group, color, name, regex in RULES for match in [regex.search(text)] if match]
    for match in DAY.finditer(text):
        try:
            day = date(*(int(n) for n in match.groups() if n))
        except ValueError:
            continue
        hits.append(('时间', 'blue', day.isoformat(), match.group()))
    for match in VERSION.finditer(text):
        hits.append(('版本/编号', 'grey', 'v' + (match[1] or match[2]), match.group()))
    return hits


def classify(path):
    if not isinstance(path, str) or not path or len(path.encode('utf8')) > 4096:
        raise ValueError('需要库内文件相对路径')
    parts = path.replace('\\', '/').split('/')
    if any(not p or p.startswith(('.', '~$')) or p == '$$TGL.DATA' or ':' in p or
           any(ord(c) < 32 for c in p) for p in parts):
        raise ValueError('路径不可包含隐藏项、盘符、控制符或上级目录')
    hits, used, conflicts = {}, set(), []
    for part in reversed(parts):
        local = {}
        for group, color, name, word in clues(part):
            if group in SINGLE and group in used:
                continue
            local.setdefault(group, {})[name] = dict(name=name, category=group, color=color,
                                                     source=part, keyword=word)
        for group, tags in local.items():
            used.add(group)
            if group in SINGLE and len(tags) > 1:
                conflicts.append(dict(category=group, source=part, candidates=sorted(tags)))
                continue
            for name, hit in tags.items():
                hits.setdefault(name, hit)
    return dict(path='/'.join(parts), matches=list(hits.values()), conflicts=conflicts)


def analyze(paths, output=None):
    counts, definitions, rows, samples = Counter(), {}, [], []
    issues = []
    total = conflicts = unmatched = 0
    for path in paths:
        if output and '\\' in path:
            raise ValueError('库内文件名含反斜线，无法生成准确的相对路径')
        total += 1
        result = classify(path)
        names = []
        for hit in result['matches']:
            name = hit['name']
            names.append(name)
            counts[name] += 1
            definitions[name] = dict(name=name, category=hit['category'], color=hit['color'], aliases='')
        if not names:
            unmatched += 1
        elif output:
            rows.append(dict(path=result['path'], tags=sorted(names)))
        conflicts += bool(result['conflicts'])
        if result['conflicts'] and len(issues) < 10:
            issues.append(dict(path=path, conflicts=result['conflicts']))
        if output is None or len(samples) < 3:
            samples.append(result)
    summary = dict(scanned=total, matched=total-unmatched, unmatched=unmatched,
                   ambiguous=conflicts, conflictExamples=issues, topTags=counts.most_common(50), preview=samples)
    if output:
        plan = dict(format='qianyu-plan-1', tags=list(definitions.values()), folders=[], files=rows)
        validate_plan(plan)
        data = json.dumps(plan, ensure_ascii=False, separators=(',', ':')).encode()
        if len(data) > 16 * 1024 * 1024:
            raise ValueError('超过签屿 16 MiB 计划限制，请按子目录分批生成')
        output.mkdir(exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile(dir=str(output), prefix='qianyu-', suffix='.json', delete=False) as f:
            f.write(data)
            summary['plan'] = f.name
    return summary


def export(root, output, folder='.'):
    if root is None or output is None or not isinstance(folder, str) or not folder:
        raise ValueError('启动时指定 --root 和 --output，folder 填库内子目录或 .')
    root, output = root.resolve(strict=True), output.resolve()
    if root == output or root in output.parents:
        raise ValueError('输出目录必须在资料库外')
    if '\\' in folder or ':' in folder or '\0' in folder:
        raise ValueError('子目录请用 / 分隔')
    scopes = scan_scopes([folder])
    return analyze(sorted(scan(root, scopes=scopes)), output)
