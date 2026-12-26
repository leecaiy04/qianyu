"""Offline classification of Qianyu relative paths. Never open document bodies."""
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

from library import date_span, directory_id, filename_time_labels, scan, scan_scopes
from prepare_import import validate_plan
import archive_profile as profile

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
VERSION = re.compile(r'(?:v(?:er(?:sion)?)?\.?\s*|版本\s*)(\d{1,4}(?:\.\d{1,4}){0,3})'
                     r'(?![a-z0-9]|\.\d)|第(\d{1,4})版', re.I)
SINGLE = {'时间', '版本/稿件', '版本/编号'}
PARCEL_CODE = re.compile(
    r'(?:单元[A-Z]{1,8}\d{4}(?=-[A-Z0-9])|'
    r'[A-Z]{1,8}\d{4}(?=-[A-Z0-9_-]+地块)|'
    r'(?<!\d)(?:\[\d{4}\]|\d{4}\s+)\d+(?:-\d+)?号地(?=地?块))', re.I)


@lru_cache(maxsize=2048)
def clues(part):
    text = unicodedata.normalize('NFKC', part)
    hits = [(group, color, name, match.group())
            for group, color, name, regex in RULES for match in [regex.search(text)] if match]
    # A parcel identifier may look like a year or month. Keep other dates in the same name.
    for label in filename_time_labels(PARCEL_CODE.sub(' ', text)):
        hits.append(('时间', 'blue', label, label))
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
            if group == '时间' and len(tags) > 1:
                # A document number and a date often repeat the same year.
                spans = {name: date_span(name) for name in tags}
                first = max(lo for lo, _ in spans.values())
                last = min(hi for _, hi in spans.values())
                if first <= last:
                    tags = {n: tags[n] for n, span in spans.items() if span == (first, last)}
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


def organize(root, folder, mode='preview', revision=None, exclude=None, choices=None, offset=0,
             *, protect_children=False, approved=None, inspect=None, ask=None, workflow=False,
             rules=None, replan=False, remote=None):
    if (root is None and remote is None) or not isinstance(folder, str) or not folder or any(c in folder for c in '\\:\0'):
        raise ValueError('请指定库内目录，使用 / 分隔')
    if mode not in ('preview','confirm','auto') or type(offset) is not int or offset < 0:
        raise ValueError('无效模式或分页位置')
    if type(replan) is not bool or (workflow and mode=='auto'):
        raise ValueError('请先预览并确认分类')
    override_exclude = exclude is not None
    if exclude is None:
        exclude = []
    if choices is None:
        choices = {}
    if (not isinstance(exclude,list) or len(exclude)>256 or
            not all(isinstance(x,str) and x and x.isprintable() and len(x)<=120 for x in exclude)
            or not isinstance(choices,dict) or not all(isinstance(v,str) for v in choices.values())):
        raise ValueError('exclude 需为标签名数组，choices 需为问题编号到选项的映射')
    if mode == 'auto' and choices:
        raise ValueError('自动模式跳过冲突，指定选项请使用 confirm')
    scan_scopes([folder])
    if remote:
        if inspect is not None or not workflow:
            raise ValueError('网盘整理只依据文件名和目录，不提供读取正文')
        return remote.organize(folder,mode=mode,revision=revision,exclude=exclude,choices=choices,
                               offset=offset,approved=approved,ask=ask,workflow=True,inspect=None,
                               rules=rules,replan=replan,override_exclude=override_exclude)
    root = root.resolve(strict=True)
    target = root / folder
    if root != target and root not in target.parents:
        raise ValueError('目录必须在资料库内')

    def identity(created=False):
        current = root
        ids = [directory_id(root)]
        for part in Path(folder).parts:
            current = current / part
            ids.append(directory_id(current))
            if protect_children and not ((workflow or created) and current == target) and os.path.lexists(current / '.qianyu'):
                raise ValueError('已跳过独立子库')
        if current.resolve(strict=True) != target:
            raise ValueError('目录包含链接')
        return ids

    ids = identity()
    metadata = target / '.qianyu'
    destination = metadata / 'plan.json'
    original_id = directory_id(metadata) if os.path.lexists(metadata) else None
    saved = prior = previous = None
    if workflow and original_id:
        if protect_children and target!=root and not os.path.lexists(metadata/profile.PROFILE):
            raise ValueError('已跳过独立子库')
        saved,prior,previous = profile.load(metadata)
    elif os.path.lexists(destination):
        raise ValueError('该目录已有 plan.json，已保留原计划')
    skipped = []

    def skip(path):
        if path != target and os.path.lexists(path / '.qianyu'):
            skipped.append(path.relative_to(target).as_posix())
            return True
        return False

    entries = scan(target, skip_directory=skip)
    def verify():
        old_skipped = sorted(skipped)
        skipped.clear()
        if identity()!=ids or scan(target,skip_directory=skip)!=entries or sorted(skipped)!=old_skipped:
            raise ValueError('确认期间目录已变化，请重新预览')
    summary, payload, settings = review(target,folder,ids,entries,skipped,saved,prior,previous,
        mode=mode,revision=revision,exclude=exclude,choices=choices,offset=offset,approved=approved,
        ask=ask,workflow=workflow,inspect=inspect,rules=rules,replan=replan,
        override_exclude=override_exclude,verify=verify)
    if payload is None:
        return summary
    return write_plan(metadata,destination,original_id,identity,ids,workflow,summary,payload,settings,previous)


def review(target,folder,ids,entries,skipped,saved,prior,previous,*,mode,revision,exclude,
           choices,offset,approved,ask,workflow,inspect,rules,replan,override_exclude,verify):
    settings = None
    reuse = saved is not None and not replan
    if reuse:
        if (rules is not None or (override_exclude and exclude!=saved['exclude']) or
                (approved is not None and approved!=saved['approved'])):
            raise ValueError('该目录已有确认方案，调整分类请用 replan=true 重新预览')
        exclude,approved = saved['exclude'],saved['approved']
    tagged = {r['path'] for r in prior['files']} if prior else set()
    paths = sorted(entries)
    pending = [path for path in paths if path not in tagged]
    local = []
    if workflow:
        local = (saved['rules'] if reuse else
                 profile.discover(paths,clues,profile.checked_rules([] if rules is None else rules)))
    digest = hashlib.sha256()
    digest.update(json.dumps([str(target), ids, sorted(skipped)]).encode())
    if previous:
        digest.update(previous)
    counts, definitions, rows, questions, examples = Counter(), {}, [], [], []
    groups = {name: Counter() for name in (*GROUPS, '时间', '版本/编号')}
    for rule in local:
        groups.setdefault(rule['category'],Counter())
    evidence = {}
    local_names = {r['name'].casefold() for r in local}
    coverage = Counter()
    missing = []
    remaining = set(choices)
    prior_tags = {row['path']:set(row['tags']) for row in prior['files']} if prior else {}
    def added_files(rows):
        if not replan or not prior:
            return len(rows)
        return sum(bool(set(row['tags'])-prior_tags.get(row['path'],set())) for row in rows)
    prefix = target.name if workflow or folder == '.' else folder
    for path in paths:
        digest.update(json.dumps([path,entries[path]]).encode())
    for index,path in enumerate(paths if replan else pending):
        if '\\' in path:
            raise ValueError('文件名含反斜线，无法生成准确路径')
        result = classify(prefix + '/' + path if prefix else path)
        hits = result['matches']
        for conflict in result['conflicts']:
            if path in tagged or (reuse and conflict['category'] not in approved):
                continue
            key = str(len(questions)+1)
            questions.append(dict(id=key, path=path, **conflict))
            if key in choices:
                remaining.remove(key)
                name = choices[key]
                if name not in conflict['candidates']:
                    raise ValueError('选项不在候选中：' + key)
                hits.append(dict(name=name,category=conflict['category'],
                                 color='red' if conflict['category']=='版本/稿件' else 'blue'))
        if local:
            hits = [hit for hit in hits if hit['name'].casefold() not in local_names]
            hits.extend(profile.matches(path,local))
        names = []
        seen = set()
        for hit in hits:
            name = hit['name']
            if name in exclude or hit['category'] in exclude or (reuse and hit['category'] not in approved):
                continue
            seen.add(hit['category'])
            evidence.setdefault(hit['category'],path)
            groups[hit['category']][name] += 1
            definitions[name] = dict(name=name,category=hit['category'],color=hit['color'],aliases='')
            names.append(name)
            counts[name] += 1
        coverage.update(seen)
        if not names and inspect and path == inspect and path not in tagged:
            missing.append(path)
        if names and (path not in tagged or replan):
            rows.append(dict(path=path,tags=names))
        if offset <= index < offset+20:
            examples.append(dict(path=path,tags=names))
    if remaining:
        raise ValueError('未知问题编号，请重新预览')
    if workflow:
        digest.update(json.dumps([sorted(exclude),choices,local,replan],sort_keys=True).encode())
    token = digest.hexdigest()
    taxonomy = [dict(category=k,files=coverage[k],distinct=len(v),labels=v.most_common(20),
                     example=evidence.get(k)) for k,v in groups.items()
                if k not in exclude and (v or (reuse and k in approved))]
    matched = added_files(rows)
    summary = dict(scanned=len(entries),matched=matched,skipped=len(skipped),
                   taxonomy=taxonomy, unmatched=len(pending)-matched,
                   skippedExamples=sorted(skipped)[:20],topTags=counts.most_common(50),
                   revision=token,questionCount=len(questions),questions=questions[offset:offset+20],
                   examples=examples,written=False)
    if workflow:
        summary.update(folder=folder,planning='reuse' if reuse else 'replan' if saved else 'first',
                       sampleScope='pending' if reuse else 'all',
                       pending=len(pending),alreadyTagged=len(entries)-len(pending),rules=local)
        if reuse:
            summary['approved'] = approved
    if mode == 'preview':
        if workflow:
            summary['nextStep'] = ('沿用本目录分类，仅确认补标。没有待贴标文件时结束。' if reuse else
                '根据本目录实际文件向用户说明分类和依据，询问调整意见。可用 rules 定制，重新预览后带 revision 和 approved 确认。')
        return summary,None,None
    if mode == 'confirm' and revision != token:
        raise ValueError('预览缺失或目录已变化，请重新预览')
    if workflow:
        if reuse and not pending:
            return summary,None,None
        if (not isinstance(approved,list) or not approved or
                any(not isinstance(k,str) or k not in groups or k in exclude or
                    (not coverage[k] and not (inspect or reuse)) for k in approved)):
            raise ValueError('请先与用户确认分类并提供 approved')
        if inspect is not None and (not isinstance(inspect,str) or inspect not in missing):
            raise ValueError('只能申请查看本次规划中未命中的单个文件')
        selected = set(approved)
        settings = dict(approved=sorted(selected),exclude=exclude,
                        rules=[r for r in local if r['category'] in selected and r['name'] not in exclude])
        for row in rows:
            row['tags'] = [n for n in row['tags'] if definitions[n]['category'] in selected]
        rows = [r for r in rows if r['tags']]
        definitions = {n:v for n,v in definitions.items() if v['category'] in selected}
        lines = ['%s（%d 份） %s' % (k,coverage[k],'、'.join(n for n,_ in groups[k].most_common(5)))
                 for k in sorted(selected)]
        if reuse and not rows and not inspect:
            return summary,None,None
        action = '沿用本目录方案补标' if reuse else '保存本目录分类方案并贴标'
        matched = added_files(rows)
        if not ask or not ask('确认%s？目录 %s\n%s\n本次新增关联涉及 %d 份，保留原记录。正文另行询问。' %
                              (action,folder,'\n'.join(lines),matched), 120):
            raise ValueError('未确认分类，本次未写入')
        if inspect:
            from archive_consent import text_tags
            extra = text_tags(target, inspect, entries[inspect], ask, selected, exclude)
            summary['content'] = extra
            if extra['tags']:
                definitions.update(extra['tags'])
                rows.append(dict(path=inspect,tags=list(extra['tags'])))
        summary.update(approved=sorted(selected),matched=matched,unmatched=len(pending)-matched,
                       rules=settings['rules'])
        summary.pop('examples')
        summary.pop('topTags')
        summary['taxonomy'] = [t for t in taxonomy if t['category'] in selected]
        if rows or replan:
            verify()
    if not rows and not (replan and prior):
        return summary,None,None
    if prior:
        for tag in prior['tags']:
            if tag['name'] in definitions and tag!=definitions[tag['name']]:
                raise ValueError('同名标签与原方案冲突，请为新标签换名')
            definitions[tag['name']] = tag
        if replan:
            additions = {row['path']:set(row['tags']) for row in rows}
            merged, seen = [], set()
            for old in prior['files']:
                names = set(old['tags']) | additions.pop(old['path'],set())
                merged.append(dict(path=old['path'],tags=sorted(names)))
                seen.add(old['path'])
            for row in rows:
                if row['path'] not in seen:
                    merged.append(row)
            rows = merged
        else:
            rows = prior['files']+rows
    plan = dict(format='qianyu-plan-1',tags=list(definitions.values()),folders=[],files=rows)
    validate_plan(plan)
    payload = json.dumps(plan,ensure_ascii=False,separators=(',',':')).encode()
    if len(payload)>16*1024*1024:
        raise ValueError('计划超过 16 MiB，请按子目录整理')
    return summary,payload,settings


def write_plan(metadata,destination,original_id,identity,ids,workflow,summary,payload,settings,previous):
    if identity()!=ids:
        raise ValueError('目标目录已变化')
    if original_id is None:
        metadata.mkdir()
    metadata_id = directory_id(metadata)
    if original_id and metadata_id!=original_id:
        raise ValueError('目录配置已变化')
    if workflow:
        def check():
            if identity(created=True)!=ids or directory_id(metadata)!=metadata_id:
                raise ValueError('目标目录已变化')
        try:
            profile.save(metadata,payload,settings,previous,check)
        except (OSError,ValueError):
            # An empty marker would make a failed first attempt look like an independent library.
            if original_id is None:
                try:
                    check()
                    metadata.rmdir()
                except (OSError,ValueError):
                    pass
            raise
        summary.update(written=True,plan=str(destination),profile=profile.PROFILE)
        return summary
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(metadata), delete=False) as f:
            temp = Path(f.name)
            f.write(payload)
        if identity(created=True)!=ids or directory_id(metadata)!=metadata_id:
            raise ValueError('目标目录已变化')
        os.link(temp,destination)
    finally:
        if temp:
            temp.unlink()
    summary.update(written=True,plan=str(destination))
    return summary
