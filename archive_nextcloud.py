"""Nextcloud archive scope. Metadata-only DAV traversal with guarded sidecar writes."""
import json
import hashlib
from collections import Counter, defaultdict
from copy import copy
from concurrent.futures import ThreadPoolExecutor
from threading import local
from collections import deque
from pathlib import PurePosixPath

import archive_profile as profile
from archive_tags import review
from cloud import valid_path
from library import scan_scopes
from nextcloud import DAV, OC, NC, WebDAV


PROPS = '<d:resourcetype/><d:getetag/><d:getcontentlength/><oc:fileid/>'
DEPENDENCIES = {'node_modules','__pycache__'}


def visible(name):
    return (name and '/' not in name and '\\' not in name and ':' not in name and
            name.isprintable() and not name.startswith(('.', '~$')) and name != '$$TGL.DATA')


def collection(fields):
    if DAV+'resourcetype' not in fields:
        raise ValueError('无法确认 Nextcloud 文件类型')
    return fields[DAV+'resourcetype'].find(DAV+'collection') is not None


def text(fields, key):
    return fields[key].text if key in fields else ''


class NextcloudArchive:
    def __init__(self, config, progress=None):
        folder = config['directory']
        if not valid_path(folder) or not all(visible(p) for p in folder.split('/')):
            raise ValueError('请指定允许整理的 Nextcloud 目录')
        self.scope = folder
        self.dav = WebDAV(dict(server=config['server'],user=config['account'],remote='',documents=folder),
                          config['password'],lambda:False)
        if config.get('gateway'):
            self.dav.gateway = tuple(config['gateway'])
        self.base = self.dav.documents + '/'
        self.progress = progress
        self.native = config.get('native') is True
        self.public_groups = config.get('nativeCategories')
        extensions = config.get('extensions',[])
        if not isinstance(extensions,list) or not all(isinstance(s,str) and s.isalnum() for s in extensions):
            raise ValueError('扩展名必须是不带点的字符串数组')
        self.extensions = {'.'+s.lower() for s in extensions}

    def close(self):
        self.dav.close()

    def listing(self,path):
        return self.dav.props(path,PROPS,strict=True)

    def resolve(self, folder):
        if not isinstance(folder,str) or (folder!='.' and not all(visible(p) and p not in DEPENDENCIES for p in folder.split('/'))):
            raise ValueError('需要授权范围内的相对目录')
        scan_scopes([folder])
        target = self.base
        for part in PurePosixPath(folder).parts:
            if target!=self.base and '.qianyu' in self.listing(target):
                raise ValueError('已跳过独立子库')
            target += part+'/'
        return target

    def browse(self,folder,offset=0):
        if type(offset) is not int or offset<0:
            raise ValueError('分页位置无效')
        target = self.resolve(folder)
        entries = self.listing(target)
        if target!=self.base and '.qianyu' in entries:
            raise ValueError('已跳过独立子库')
        names = sorted((PurePosixPath(folder)/name).as_posix() for name,fields in entries.items()
                       if visible(name) and name not in DEPENDENCIES and collection(fields))
        return dict(scope=self.scope,folder=folder,folders=names[offset:offset+50],total=len(names))

    def scan(self,target,relations=None,paths=None):
        workers = local()
        clients = []
        props = PROPS + ('<nc:system-tags/>' if relations is not None else '')
        def read(prefix):
            if not hasattr(workers,'dav'):
                workers.dav = copy(self.dav)
                workers.dav.connection = None
                clients.append(workers.dav)
            return workers.dav.props(target+prefix,props,strict=True)
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                return self.collect(lambda p:pool.submit(read,p),relations,paths)
        finally:
            for client in clients:
                client.close()

    def collect(self,submit,relations,paths=None):
        files, skipped = {}, []
        parents = None
        if paths is not None:
            parents = {p.as_posix() for path in paths for p in PurePosixPath(path).parents}
        stack = deque([''])
        active = deque()
        marker = False
        visited = 0
        while stack or active:
            while stack and len(active)<3:
                prefix = stack.popleft()
                active.append((prefix,submit(prefix)))
            prefix,job = active.popleft()
            entries = job.result()
            visited += 1
            if self.progress and visited%10==0:
                self.progress('已扫描 %d 个目录、%d 个文件' % (visited,len(files)))
            if '.qianyu' in entries:
                if prefix:
                    skipped.append(prefix[:-1])
                    continue
                if not collection(entries['.qianyu']):
                    raise ValueError('目标 .qianyu 不是目录')
                marker = True
            for name,fields in entries.items():
                if not visible(name):
                    continue
                rel = prefix+name
                if collection(fields):
                    if parents is not None and rel not in parents:
                        continue
                    if name in DEPENDENCIES:
                        skipped.append(rel)
                    else:
                        stack.append(rel+'/')
                    continue
                if paths is not None and rel not in paths:
                    continue
                if self.extensions and PurePosixPath(name).suffix.lower() not in self.extensions:
                    continue
                file_id = text(fields,OC+'fileid')
                etag = text(fields,DAV+'getetag')
                if not file_id or not file_id.isdecimal() or not etag:
                    raise ValueError('文件缺少标识或版本，已停止整理')
                files[rel] = (file_id,etag,text(fields,DAV+'getcontentlength'))
                if relations is not None:
                    if NC+'system-tags' not in fields:
                        raise ValueError('Nextcloud 未提供文件原生标签')
                    relations[rel] = {node.text for node in fields[NC+'system-tags'].findall(NC+'system-tag')}
        return files,sorted(skipped),marker

    def config(self,target,marker):
        if not marker:
            return (None,None,None),{}
        folder = target+'.qianyu/'
        found = self.listing(folder)
        if profile.PROFILE not in found:
            if target!=self.base or 'plan.json' in found:
                raise ValueError('已跳过独立子库或已有外部计划')
            return (None,None,None),{}
        old = {}
        for key in (profile.PROFILE,'plan.json'):
            if key not in found or collection(found[key]):
                raise ValueError('远程分类方案不完整')
            _,data = self.dav.request('GET',folder+key,(200,))
            etag = self.dav.etag
            if not etag or etag.startswith('W/'):
                raise ValueError('无法校验远程计划版本')
            old[key] = (data,etag)
        return profile.decode(old[profile.PROFILE][0],old['plan.json'][0]),old

    def organize(self,folder,**options):
        target = self.resolve(folder)
        label = (PurePosixPath(self.scope)/folder).as_posix()
        files, skipped, marker = self.scan(target)
        state,old = self.config(target,marker)

        def verify():
            if self.resolve(folder)!=target or self.scan(target)!=(files,skipped,marker):
                raise ValueError('确认期间云端目录变化，请重新预览')
            if self.config(target,marker)[1]!=old:
                raise ValueError('云端分类方案已变化，请重新预览')

        summary,payload,settings = review(PurePosixPath(label),'Nextcloud/'+label,
            ['nextcloud',self.scope,target],files,skipped,*state,verify=verify,**options)
        summary.update(scope=self.scope,folder=folder,extensions=sorted(self.extensions))
        if payload is not None:
            self.save(target,marker,old,payload,settings)
            summary.update(written=True,plan=(PurePosixPath(folder)/'.qianyu/plan.json').as_posix(),
                           profile=profile.PROFILE)
        return summary

    def publish(self,folder,mode='preview',revision=None,ask=None,categories=None,subfolder=None,page=None):
        if not self.native or mode not in ('preview','confirm'):
            raise ValueError('未开启原生标签或模式无效')
        target = self.resolve(folder)
        if subfolder is not None and subfolder!='.' and (
                not isinstance(subfolder,str) or not all(visible(p) and p not in DEPENDENCIES for p in subfolder.split('/'))):
            raise ValueError('分批发布范围应为计划内的相对子目录')
        marker = '.qianyu' in self.listing(target)
        (settings,plan,raw),old = self.config(target,marker)
        if not plan:
            raise ValueError('请先确认这个目录的签屿分类计划')
        groups = {t['name']:t['category'] for t in plan['tags']}
        permitted = set(groups.values())
        if self.public_groups is not None:
            permitted.intersection_update(self.public_groups.get(folder,[]))
        if categories is None:
            categories = sorted(permitted)
        if not isinstance(categories,list) or not categories or not all(isinstance(c,str) and c in permitted for c in categories):
            raise ValueError('请仅指定此目录获准发布的标签分类')
        selected = set(categories)
        paths = {row['path'] for row in plan['files']
                 if any(groups[name] in selected for name in row['tags']) and
                 (subfolder is None or (subfolder=='.' and '/' not in row['path']) or
                  row['path'].startswith(subfolder+'/'))}
        # Page the stable plan, not the shrinking set of missing associations.
        pages = (len(paths)+149)//150
        if page is not None:
            if type(page) is not int or not 1<=page<=max(1,pages):
                raise ValueError('页码超出计划范围')
            paths = set(sorted(paths)[(page-1)*150:page*150])
        web = {}
        files,skipped,marker = self.scan(target,web,paths)
        if not marker:
            raise ValueError('目录方案已被移动，请重新预览')
        pending = []
        for row in plan['files']:
            path = row['path']
            if path not in files:
                continue
            wanted = {n for n in row['tags'] if groups[n] in selected}
            # Nextcloud may return only a subset of a file's tags in directory listings.
            if web[path] and wanted-web[path]:
                web[path].update(self.dav.file_tags(files[path][0]).values())
            for name in row['tags']:
                if groups[name] in selected and name not in web[path]:
                    pending.append((path,files[path][0],name))
        digest = hashlib.sha256(raw+json.dumps([target,subfolder,page,pending,sorted(selected),sorted(files.items())]).encode()).hexdigest()
        names = Counter(n for _,_,n in pending)
        summary = dict(folder=folder,scope=self.scope,revision=digest,added=0,
                       files=len({p for p,_,_ in pending}),pending=len(pending),
                       labels=names.most_common(100),distinct=len(names),skipped=len(skipped),
                       subfolder=subfolder,checked=len(files),missing=len(paths)-len(files),page=page,pages=pages)
        if mode=='preview' or not pending:
            return summary
        if revision!=digest:
            raise ValueError('待发布内容发生变化，请重新预览')
        scope = str(PurePosixPath(self.scope)/folder)
        if subfolder is not None:
            scope += '（仅根目录文件）' if subfolder=='.' else '/'+subfolder
        if page is not None:
            scope += '（第 %d/%d 页）' % (page,pages)
        note = '确认将 %d 个标签、%d 条关联添加到 Nextcloud 的 %s？标签名可能对其他用户可见。\n%s' % (
            len(names),len(pending),scope,'、'.join(list(names)[:30]))
        if not ask or not ask(note,120):
            raise ValueError('未确认发布原生标签')
        if self.config(target,marker)[1]!=old:
            raise ValueError('远程计划已变化，请重新预览')
        catalog = self.dav.catalog()
        for name in names:
            if name not in catalog:
                record = dict(name=name,userVisible=True,userAssignable=True)
                self.dav.request('POST','systemtags/',(201,409),json.dumps(record).encode(),
                                 **{'Content-Type':'application/json'})
                catalog = self.dav.catalog()
                if name not in catalog:
                    raise ValueError('原生标签不可分配，请检查权限和同名标签')
        folders = defaultdict(list)
        for path,file_id,name in pending:
            directory,_,leaf = path.rpartition('/')
            folders[directory].append((leaf,file_id,name))
        connections = local()
        clients = []
        def apply(entry):
            file_id,labels = entry
            if not hasattr(connections,'dav'):
                connections.dav = copy(self.dav)
                connections.dav.connection = None
                clients.append(connections.dav)
            for name in labels:
                status,_ = connections.dav.request('PUT','systemtags-relations/files/'+file_id+'/'+catalog[name],(201,204,409),b'')
                if status==409 and connections.dav.file_tags(file_id).get(catalog[name])!=name:
                    raise ValueError('标签关联冲突，未能确认同一文件已有该标签')
            return len(labels)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                for directory,batch in folders.items():
                    parent = target+(directory+'/' if directory else '')
                    current = self.listing(parent)
                    if (directory and '.qianyu' in current) or any(
                            leaf not in current or text(current[leaf],OC+'fileid')!=file_id or
                            text(current[leaf],DAV+'getetag')!=files[str(PurePosixPath(directory)/leaf)][1]
                            for leaf,file_id,_ in batch):
                        raise ValueError('文件已移动或出现独立子库，请重新预览')
                    # Keep all changes to a given file on one worker.
                    grouped = defaultdict(list)
                    for _,file_id,name in batch:
                        grouped[file_id].append(name)
                    jobs = list(grouped.items())
                    for offset in range(0,len(jobs),16):
                        for added in pool.map(apply,jobs[offset:offset+16]):
                            summary['added'] += added
                        if self.progress:
                            self.progress('已提交 %d/%d 条关联' % (summary['added'],len(pending)))
                    readback = self.dav.props(parent,PROPS+'<nc:system-tags/>',strict=True)
                    confirmed = {}
                    for leaf,file_id,name in batch:
                        fields = readback.get(leaf,{})
                        if text(fields,OC+'fileid')!=file_id:
                            raise ValueError('文件标识已改变，已暂停')
                        if NC+'system-tags' in fields and name in {t.text for t in fields[NC+'system-tags'].findall(NC+'system-tag')}:
                            continue
                        if file_id not in confirmed:
                            confirmed[file_id] = self.dav.file_tags(file_id)
                        if confirmed[file_id].get(catalog[name])!=name:
                            raise ValueError('云端关联回读不一致，已暂停，请重新预览差异')
        finally:
            for client in clients:
                client.close()
        summary.update(verified=summary['added'],pending=0)
        return summary

    def save(self,target,marker,old,payload,settings):
        folder = target+'.qianyu/'
        config = profile.encode(payload,settings)
        if not marker:
            self.dav.request('MKCOL',folder,(201,))
        written = {}
        try:
            for key,data in (('plan.json',payload),(profile.PROFILE,config)):
                guard = {'If-Match':old[key][1]} if key in old else {'If-None-Match':'*'}
                self.dav.request('PUT',folder+key,(204,) if key in old else (201,),data,
                                 **{'Content-Type':'application/json',**guard})
                _,actual = self.dav.request('GET',folder+key,(200,))
                if actual!=data or not self.dav.etag:
                    raise ValueError('签屿目录配置写入后校验失败，请核对云端文件')
                written[key] = self.dav.etag
        except (OSError,ValueError) as error:
            for key,etag in written.items():
                try:
                    if key in old:
                        self.dav.request('PUT',folder+key,(204,),old[key][0],
                                         **{'Content-Type':'application/json','If-Match':etag})
                    else:
                        self.dav.request('DELETE',folder+key,(204,),**{'If-Match':etag})
                except (OSError,ValueError):
                    raise ValueError('恢复失败，请检查目标 .qianyu 内的配置') from error
            raise
