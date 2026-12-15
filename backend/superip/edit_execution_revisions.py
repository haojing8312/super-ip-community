"""Recoverable parameter transactions inside a task-owned instance.

Native validators keep their original instance path. A journal and byte copies
preserve the prior accepted project until the next checkpoint is committed.
"""
from pathlib import Path
import json
import shutil
import uuid
import hashlib

from .media_runner import MediaFailure

JOURNAL='motion-revision-transaction.json'
IGNORED={'node_modules','.venv','tmp','.cache'}


def checksum(path):
    with path.open('rb') as stream:
        value=hashlib.sha256()
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def files(root):
    root=Path(root)
    for p in root.rglob('*'):
        if p.is_symlink() or getattr(p,'is_junction',lambda:False)():
            raise MediaFailure('motion_checkpoint_changed','工程包含无法核验的文件链接。')
        if p.is_file() and not IGNORED.intersection(p.relative_to(root).parts):
            yield p


def copy_file(source,target):
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(source,target)


def contained(directory,path):
    directory=Path(directory).resolve()
    if not path.resolve().is_relative_to(directory):
        raise MediaFailure('motion_checkpoint_changed','方案资料超出原任务目录。')
    for p in [path,*path.parents]:
        if p==directory:break
        if p.is_symlink() or getattr(p,'is_junction',lambda:False)():
            raise MediaFailure('motion_checkpoint_changed','方案资料包含无法核验的文件链接。')


def begin(directory,instance,state):
    from .motiongit_session import save
    directory=Path(directory);instance=Path(instance)
    contained(directory,instance)
    current=json.loads((directory/'motion-agent-state.json').read_text(encoding='utf-8'))
    if current.get('generation',0)!=state.get('generation',0) or current.get('identity')!=state.get('identity'):
        raise MediaFailure('motion_checkpoint_changed','方案调整前任务状态已变化，请重新读取。')
    if (directory/JOURNAL).exists():
        raise MediaFailure('motion_revision_busy','上次方案调整尚未完成核对，请继续原任务。')
    token=uuid.uuid4().hex
    backup=directory/'revisions'/token/'before'
    contained(directory,backup)
    mutable=state.get('active_outputs',[]) if state.get('running_step') else []
    for name,expected in state.get('artifacts',{}).items():
        if any(name==p or name.startswith(p+'/') for p in mutable):continue
        p=instance/name
        contained(instance,p)
        if not p.is_file() or checksum(p)!=expected:
            raise MediaFailure('motion_checkpoint_changed','已保存工程在调整前发生变化，原任务已停止。')
    for p in files(instance):copy_file(p,backup/p.relative_to(instance))
    backup.mkdir(parents=True,exist_ok=True)
    record={'schema':1,'id':token,'identity':state['identity'],'instance':instance.name,'before_state':state,
            'files':{p.relative_to(backup).as_posix():checksum(p) for p in files(backup)}}
    save(directory/JOURNAL,record)
    return record


def recover(directory,identity):
    from .motiongit_session import save
    directory=Path(directory);marker=directory/JOURNAL
    if not marker.is_file():return False
    record=json.loads(marker.read_text(encoding='utf-8'))
    token=record.get('id','');name=record.get('instance','')
    if (record.get('identity')!=identity or not isinstance(token,str) or len(token)!=32
            or any(c not in '0123456789abcdef' for c in token) or Path(name).name!=name or not name.startswith('instance-')):
        raise MediaFailure('motion_checkpoint_changed','方案调整记录与原任务不一致。')
    instance=directory/name;version=directory/'revisions'/token;backup=version/'before'
    contained(directory,instance);contained(directory,backup)
    if instance.is_symlink() or backup.is_symlink() or not instance.is_dir() or not backup.is_dir():
        raise MediaFailure('motion_checkpoint_changed','方案调整资料不完整，已有结果已保留。')
    # A durable state commit precedes journal retirement. Never roll it back.
    current=json.loads((directory/'motion-agent-state.json').read_text(encoding='utf-8'))
    if current.get('committed_revision')==token:
        marker.rename(version/'committed-journal.json');return False
    expected=set(record['files'])
    for relative in expected:
        p=backup/relative
        if (not p.resolve().is_relative_to(backup.resolve()) or not p.is_file() or p.is_symlink()
                or checksum(p)!=record['files'][relative]):
            raise MediaFailure('motion_checkpoint_changed','方案备份文件无法核验。')
    # New failed outputs are preserved, not deleted. Existing files are restored.
    for p in list(files(instance)):
        relative=p.relative_to(instance)
        if relative.as_posix() not in expected:
            target=version/'rejected'/relative;target.parent.mkdir(parents=True,exist_ok=True);p.rename(target)
    for relative in expected:
        dest=instance/relative
        contained(instance,dest)
        if dest.is_file():
            if checksum(dest)==record['files'][relative]:continue
            # In-place copy would also change hard-linked input bytes, or fail
            # on immutable files in the SDK vault. Preserve the rejected entry.
            rejected=version/'rejected'/relative
            if rejected.exists():rejected=rejected.with_name(rejected.name+'.'+uuid.uuid4().hex)
            rejected.parent.mkdir(parents=True,exist_ok=True)
            dest.rename(rejected)
        copy_file(backup/relative,dest)
    save(directory/'motion-agent-state.json',record['before_state'])
    marker.rename(version/'rolled-back-journal.json')
    return True


def invalidate(directory,instance,record,extra_outputs=()):
    """Conservative dependencies: all native outputs depend on the parameters."""
    instance=Path(instance);target=Path(directory)/'revisions'/record['id']/'invalidated'
    for name,expected in record['files'].items():
        p=instance/name
        if p.suffix.lower() in {'.mp4','.wav','.mp3','.png','.jpg','.jpeg'} and (
                not p.is_file() or checksum(p)!=expected):
            raise MediaFailure('motion_checkpoint_changed','原素材在调整方案时发生变化，已停止本次操作。')
    if any(name!='out' for name in extra_outputs):
        raise MediaFailure('motion_checkpoint_changed','待更新的结果范围无法确认，已停止本次操作。')
    for name in ('plan','project','stills','checks','plan.json','output.mp4','final.mp4',
                 'legacy-plan','legacy-plan.json','legacy-project','legacy-checks','legacy-output.mp4',*extra_outputs):
        p=instance/name
        if p.exists():
            if p.is_symlink():raise MediaFailure('motion_checkpoint_changed','工程输出包含无效链接。')
            target.mkdir(parents=True,exist_ok=True);p.rename(target/name)


def finish(directory,record):
    marker=Path(directory)/JOURNAL
    marker.rename(Path(directory)/'revisions'/record['id']/'committed-journal.json')
