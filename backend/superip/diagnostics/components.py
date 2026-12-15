"""Small durable machine-component histories, including the original blocker."""
from __future__ import annotations

from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import re
import threading
import uuid

from .error_details import process_failure_details
from .event_schema import utc_now
from .safe_io import read_json, safe_path

process_observer = ContextVar('diagnostic_component_process', default=None)
COMPONENTS = ('workbuddy', 'source-browser')


def project_record(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in ('id','cause_id','instance_id','command_hash'):
        item=value.get(key)
        if isinstance(item,str) and re.fullmatch(r'[a-f0-9]{32}|[a-f0-9]{64}',item):result[key]=item
    for key in ('operation','phase','status','error_type','executable'):
        item=value.get(key)
        if isinstance(item,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,95}',item):result[key]=item
    for key in ('at','started_at','finished_at'):
        from .projection import timestamp
        if timestamp(value.get(key)):result[key]=value[key]
    for key in ('pid','duration_ms','timeout_seconds','terminate_exit_code','stdout_bytes','stderr_bytes','errno','winerror'):
        if type(value.get(key)) is int:result[key]=value[key]
    for key in ('tree_stopped','parent_stopped','probe','timed_out','quarantined','probe_only','browser_opened'):
        if type(value.get(key)) is bool:result[key]=value[key]
    result.update(process_failure_details(value))
    if isinstance(value.get('os_error_names'),list):
        result['os_error_names']=[name for name in value['os_error_names'][:16]
                                  if name in {'EACCES','EPERM','ENOENT','ENOMEM','ENOSPC','EIO','ETIMEDOUT','ECONNREFUSED','ECONNRESET'}]
    for key in ('signatures','os_error_codes'):
        values=value.get(key)
        if isinstance(values,list):
            result[key]=[x for x in values[:32] if (type(x) is int if key=='os_error_codes' else isinstance(x,str) and re.fullmatch('[a-z_]{1,64}',x))]
    return result


class PipeCapture:
    """Drain without backpressure; retain bounded head/tail in memory only."""
    def __init__(self, stream, limit=65536):
        self.stream,self.limit=stream,limit
        self.first,self.tail,self.total=bytearray(),b'',0
        self.thread=None
        if stream is not None:
            self.thread=threading.Thread(target=self._read,daemon=True)
            self.thread.start()

    def _read(self):
        try:
            while True:
                block=self.stream.read(4096)
                if not block:break
                self.total+=len(block)
                self.first.extend(block[:max(0,self.limit//2-len(self.first))])
                self.tail=(self.tail+block)[-self.limit//2:]
        except (OSError,ValueError):
            pass

    def result(self):
        if self.thread:self.thread.join(timeout=.5)
        remaining=min(len(self.tail),max(0,self.total-len(self.first)))
        return bytes(self.first)+(self.tail[-remaining:] if remaining else b'')


class ComponentEvidence:
    def __init__(self, root, component):
        if component not in COMPONENTS:raise ValueError('invalid component')
        self.root=Path(root).absolute() if root is not None else None
        self.component=component
        self.lock=threading.RLock()
        self.instance=uuid.uuid4().hex
        self.current={}
        self.write_failures=0

    def record(self, value):
        entry=project_record({'at':utc_now(),'instance_id':self.instance,**value})
        with self.lock:
            self.current=entry
            if self.root is None:return
            directory=self.root/'diagnostics/components'
            path=directory/(self.component+'.json')
            temporary=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
            try:
                if not safe_path(self.root,path) or not safe_path(self.root,temporary):raise OSError('unsafe_path')
                old,_=read_json(self.root,path,512*1024)
                history=old.get('history',[]) if isinstance(old,dict) and isinstance(old.get('history'),list) else []
                history=[project_record(x) for x in history[-63:]]
                history.append(entry)
                cause=project_record(old.get('last_failure')) if isinstance(old,dict) else {}
                if entry.get('status') in {'failed','cleanup_uncertain'}:cause=entry
                directory.mkdir(parents=True,exist_ok=True)
                temporary.write_text(json.dumps({'schema':1,'current':entry,'last_failure':cause,'history':history,
                                                 'write_failures':self.write_failures},ensure_ascii=False,separators=(',',':')),encoding='utf-8')
                temporary.replace(path)
            except (OSError,ValueError,TypeError):
                self.write_failures+=1

    def command(self, argv, *, probe=False):
        # Only a fixed command category and digest; no path, environment or
        # arbitrary argument strings enter ordinary diagnostics.
        strings=list(map(str,argv));base=Path(strings[0]).name.lower() if strings else 'unknown'
        executable=base if base in {'node','node.exe','codebuddy','codebuddy.exe','npm','npm.cmd','npm.exe','python','python.exe'} else 'configured_program'
        operation='version' if '--version' in strings else 'npm_prefix' if 'prefix' in strings else 'install' if 'install' in strings else 'update' if 'update' in strings else 'command'
        return {'id':uuid.uuid4().hex,'operation':operation,'executable':executable,'probe':probe,
                'command_hash':hashlib.sha256(json.dumps(strings).encode()).hexdigest(),'started_at':utc_now()}


def collect_components(root):
    result={};sources=[]
    for name in COMPONENTS:
        value,info=read_json(root,Path(root)/'diagnostics/components'/(name+'.json'),512*1024)
        sources.append({'source':'component:'+name,**info,'required':info['status'] not in {'missing','collected'}})
        if isinstance(value,dict):
            result[name]={'current':project_record(value.get('current')),'last_failure':project_record(value.get('last_failure')),
                          'history':[project_record(x) for x in value.get('history',[])[:64]] if isinstance(value.get('history'),list) else [],
                          'write_failures':value.get('write_failures',0) if type(value.get('write_failures',0)) is int else 0}
    return result,sources
