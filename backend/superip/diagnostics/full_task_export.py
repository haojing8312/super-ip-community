"""Stream original task files into one local ZIP beside the technical report."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from .safe_io import safe_path


def _session_secret(name):
    name = name.lower()
    return (name.startswith(('motion-agent-mcp-', 'harness-mcp-', '.env')) or
            name in {'credentials.json', 'cookies', 'login data', 'motiongit.key.json'} or
            name.endswith(('.key', '.pem', '.pfx')))


def _copy_task(archive, root, directory, prefix, record):
    if not directory.is_dir() or not safe_path(root, directory):
        record['gaps'].append({'path':'.', 'reason':'missing_or_unsafe_task_directory'})
        return
    pending = [directory]
    while pending:
        folder = pending.pop()
        try:
            paths = sorted(folder.iterdir())
        except OSError:
            record['gaps'].append({'path':folder.relative_to(directory).as_posix(), 'reason':'unreadable'})
            continue
        for path in paths:
            rel = path.relative_to(directory).as_posix()
            if _session_secret(path.name):
                record['excluded'].append({'path':rel,'reason':'credential_file'})
                continue
            if not safe_path(root, path):
                record['gaps'].append({'path':rel,'reason':'unsafe_path'})
                continue
            try:
                metadata=path.stat(follow_symlinks=False)
            except OSError:
                record['gaps'].append({'path':rel,'reason':'unreadable'})
                continue
            if stat.S_ISDIR(metadata.st_mode):
                pending.append(path)
                continue
            if not stat.S_ISREG(metadata.st_mode):
                record['gaps'].append({'path':rel,'reason':'not_regular'})
                continue
            try:
                stream = path.open('rb')
            except OSError:
                record['gaps'].append({'path':rel,'reason':'unreadable'})
                continue
            with stream:
                before = os.fstat(stream.fileno())
                if not os.path.samestat(before,metadata) or not safe_path(root,path):
                    record['gaps'].append({'path':rel,'reason':'changed_during_export'})
                    continue
                digest = hashlib.sha256()
                size = 0
                with archive.open(prefix+'/'+rel, 'w', force_zip64=True) as target:
                    # A running process may append to its log during export.
                    while size < before.st_size:
                        chunk = stream.read(min(1024**2, before.st_size-size))
                        if not chunk:
                            break
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                after = os.fstat(stream.fileno())
                if size != before.st_size or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
                    record['gaps'].append({'path':rel,'reason':'changed_during_export'})
                record['files'].append({'path':rel,'bytes':size,'sha256':digest.hexdigest()})


def build_packet(app, bundle, technical):
    """Only reports already authorized by the service can select a task root."""
    reports = ([bundle.task_report] if bundle.task_report else []) + bundle.task_reports
    if not bundle.owner:
        return None
    selection=getattr(bundle,'selection',{})
    if selection.get('focus_supplied'):
        focus={(r['scope'],r['id']) for r in selection.get('focus_tasks',[])}
        reports=[r for r in reports if (r.get('scope'),r.get('task',{}).get('id')) in focus]
        if not reports:
            return None
    # Explicit task exports and the desktop's resolved task context use only
    # the authorized task IDs and events explicitly linked as their children.
    task_ids = ({report.get('task', {}).get('id') for report in reports}
                if bundle.task_report is not None or selection.get('focus_supplied') else None)
    if task_ids is not None:
        task_ids.discard(None)
    temp = Path(bundle.root)/'diagnostics'/'exports'
    if not safe_path(bundle.root,temp):
        raise OSError('Invalid diagnostic export path')
    temp.mkdir(parents=True,exist_ok=True)
    fd, name = tempfile.mkstemp(dir=temp,suffix='.zip')
    os.close(fd)
    path = Path(name)
    index = {'schema':2,'report_id':bundle.report_id,'tasks':[]}
    try:
        with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
            archive.writestr('说明.txt','tasks/ 下为本次收集的原始任务文件；technical-history/ 保存当前账号或指定任务现存的结构化技术事件，经脱敏后导出，不沿用概览的条数上限。task-files.json 列出摘要、读取异常与范围。diagnostics.zip 是便于快速查看的设备、任务时间线和故障索引，概览节选不替代完整原始记录。未记录或已丢失的数据不能补造。\n')
            archive.writestr('diagnostics.zip',technical)
            for report in reports:
                scope = report.get('scope')
                task = report.get('task',{})
                uid = task.get('id')
                record = {'scope':scope,'id':uid,'business_number':task.get('business_number'),
                          'files':[],'excluded':[],'gaps':[]}
                index['tasks'].append(record)
                manager = {'production':'production','ai-edit':'ai_edit_effects'}.get(scope)
                if not manager or not isinstance(uid,str) or not re.fullmatch(r'[\w-]{1,128}',uid,re.ASCII):
                    record['gaps'].append({'reason':'task_not_resolved'})
                    continue
                root = Path(getattr(app.state,manager).root).absolute()
                _copy_task(archive,root,root/uid,'tasks/'+scope+'/'+uid,record)
                # Absence of a native first cause cannot become "complete" just
                # because every file left in the task directory was readable.
                details = next((x.get('details',{}) for x in report.get('files',[])
                                if x.get('name')=='motion-runtime-diagnostics.json'),{})
                stages = {x.get('step') for x in details.get('failure_history',[])}
                names = [x['path'] for x in record['files'] if x['bytes']]
                if 'setup' in stages and not any(re.fullmatch(r'setup-[a-f0-9]+\.log',Path(n).name) for n in names):
                    record['gaps'].append({'reason':'setup_log_missing'})
                if 'plan' in stages and not any(n.startswith('planning-failures/') or n.endswith(('/plan/report.json','/plan/plan.json','/plan/host-plan.json','/legacy-plan.json')) for n in names):
                    record['gaps'].append({'reason':'plan_report_missing'})
                if 'review_plan' in stages and not any(n.endswith(('/plan/review.json','/plan/host-plan.json')) for n in names):
                    record['gaps'].append({'reason':'plan_review_missing'})
                record['investigation']={
                    'native_plan_failures':[n for n in names if n.startswith('planning-failures/') and n.endswith('.json')],
                    'review_pages':[n for n in names if n.startswith('review-') and n.endswith('/coverage.json')],
                    'session_checkpoint':'motion-agent-state.json' if 'motion-agent-state.json' in names else None,
                    'host_history':'edit-host-state.json' if 'edit-host-state.json' in names else None}
            from .retained_history import write_history
            index['retained_history']=write_history(archive, bundle.root, bundle.owner, task_ids=task_ids)
            partial = bundle.partial or any(r['gaps'] for r in index['tasks']) or index['retained_history']['status']!='complete'
            index['status']='incomplete' if partial else 'complete'
            archive.writestr('task-files.json',json.dumps(index,ensure_ascii=False,indent=2))
        return path,partial
    except BaseException:
        path.unlink(missing_ok=True)
        raise
