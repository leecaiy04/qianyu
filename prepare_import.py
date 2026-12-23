"""Compile a Codex folder plan into a desktop Qianyu JSON backup."""
import argparse
import json
from pathlib import Path

from library import COLORS, scan


def check(ok, message):
    if not ok:
        raise ValueError(message)


def validate_plan(plan):
    check(isinstance(plan, dict) and set(plan) == {'format', 'tags', 'folders', 'files'}
          and plan['format'] == 'qianyu-plan-1', '计划格式错误')
    for field in ('tags', 'folders', 'files'):
        check(isinstance(plan[field], list), field + ' 必须是数组')
    names = set()
    for tag in plan['tags']:
        check(isinstance(tag, dict) and set(tag) == {'name', 'category', 'color', 'aliases'}
              and all(isinstance(v, str) for v in tag.values()), '标签字段错误')
        name, group = tag['name'], tag['category']
        check(0 < len(name) <= 120 and name == name.strip() and '/' not in name
              and not name.startswith('#') and tag['color'] in COLORS
              and all(p.strip() and p == p.strip() for p in group.split('/') if group)
              and not any(c in name + group + tag['aliases'] for c in '\r\n\0'), '标签定义无效 ' + name)
        check(name.casefold() not in names, '重复名称 ' + name)
        names.add(name.casefold())
    defined = {tag['name'] for tag in plan['tags']}
    rules, specific = {}, {}
    for section, target in [('folders', rules), ('files', specific)]:
        for row in plan[section]:
            check(isinstance(row, dict) and set(row) == {'path', 'tags'}, section + ' 字段错误')
            path, tags = row['path'], row['tags']
            check(isinstance(path, str) and path not in target and '\\' not in path and '\0' not in path
                  and not (len(path) >= 2 and path[1] == ':' and path[0].isalpha())
                  and ((path == '.' and section == 'folders')
                       or all(p and not p.startswith(('.', '~$')) and p != '$$TGL.DATA' for p in path.split('/'))),
                  '重复或非法路径 ' + str(path))
            check(isinstance(tags, list) and tags and all(isinstance(t, str) and t in defined for t in tags),
                  '标签为空或未定义 ' + path)
            target[path] = set(tags)
    return rules, specific


def match_plan(path, folders, files, unused=None):
    matches = {}
    parent = path.rpartition('/')[0]
    while True:
        key = parent or '.'
        if key in folders:
            for name in folders[key]:
                matches.setdefault(name, key)
            if unused is not None:
                unused.discard(key)
        if not parent:
            break
        parent = parent.rpartition('/')[0]
    for name in files.get(path, ()):
        matches[name] = path
    return matches


def prepare(root, plan):
    rules, specific = validate_plan(plan)
    paths = scan(root)
    for path in specific:
        check(path in paths, '扫描未找到文件 ' + path)
    records, unused = [], set(rules)
    for path in sorted(paths):
        tags = match_plan(path, rules, specific, unused)
        if tags:
            records.append(dict(path=path, tags=sorted(tags), note='', starred=False))
    check(not unused, '目录没有可扫描文件 ' + ', '.join(sorted(unused)))
    return dict(format='qianyu-1', tags=plan['tags'], files=records)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('output', type=Path, nargs='?')
    args = parser.parse_args()
    try:
        root = args.root.resolve(strict=True)
        result = prepare(root, json.loads(args.plan.read_text(encoding='utf-8-sig')))
        print('标签 %d 个，匹配文件 %d 个' % (len(result['tags']), len(result['files'])))
        if args.output:
            check(root not in args.output.resolve().parents, '输出文件应放在资料库外')
            with args.output.open('x', encoding='utf8') as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2)
    except (ValueError, OSError) as error:
        parser.error(str(error))
