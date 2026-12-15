"""Small immutable JSON inputs required by some declared template contracts."""
from pathlib import Path
import hashlib,json,re
from .feature_updates import _process_lock
from .edit_template_library import _write as write
from .media_runner import MediaFailure
from .read_verification import file_digest

LIMIT=2*1024*1024
def fail():return MediaFailure('template_input_invalid','补充资料需为有效 JSON 文件，单个最多2MB、每套模板最多8个。')
def root(data,user,item):
    if item.get('profile') not in {'motiongit-content-v1', 'motiongit-content-v2'} or not re.fullmatch('[a-f0-9]{64}',item.get('revision','')):raise fail()
    owner=hashlib.sha256(str(user).encode()).hexdigest()
    return Path(data)/'editing-templates/inputs'/owner/item['revision']
def snapshot(data,user,item):
    folder=root(data,user,item);active=folder/'active.json'
    if not active.is_file():return []
    result=json.loads(active.read_text(encoding='utf-8'))
    if not isinstance(result,list) or len(result)>8:raise fail()
    rows=[]
    for row in result:
        if not isinstance(row,dict) or set(row)!={'name','sha256','size'} or not re.fullmatch('[a-f0-9]{64}',row['sha256']):raise fail()
        path=folder/(row['sha256']+'.json')
        if path.is_symlink() or not path.is_file() or path.stat().st_size!=row['size'] or file_digest(path)!=row['sha256']:raise fail()
        rows.append({**row,'_path':str(path),'role':'text.data'})
    return rows
def public(rows):return [{k:row[k] for k in ('name','sha256','size')} for row in rows]
def upload(data,user,item,name,raw):
    if not isinstance(name,str) or not re.fullmatch(r'[\w.-]{1,96}\.json',name,re.UNICODE|re.I) or '..' in name or not 0<len(raw)<=LIMIT:raise fail()
    from .local_text_results import unique_fields
    try:
        def bad_number(value):raise ValueError()
        value=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique_fields,parse_constant=bad_number)
        if not isinstance(value,(dict,list)):raise ValueError()
        normalized=json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
        if len(normalized)>LIMIT:raise ValueError()
    except (ValueError,UnicodeError):raise fail() from None
    folder=root(data,user,item);folder.mkdir(parents=True,exist_ok=True)
    with _process_lock(folder/'upload.lock'):
        current=public(snapshot(data,user,item));current=[row for row in current if row['name']!=name]
        if len(current)>=8:raise fail()
        sha=hashlib.sha256(normalized).hexdigest();target=folder/(sha+'.json')
        if target.exists():
            if target.is_symlink() or file_digest(target)!=sha:raise fail()
        else:target.write_bytes(normalized)
        current.append({'name':name,'sha256':sha,'size':len(normalized)});write(folder/'active.json',current)
    return current
def clear(data,user,item):
    folder=root(data,user,item);folder.mkdir(parents=True,exist_ok=True)
    with _process_lock(folder/'upload.lock'):write(folder/'active.json',[])
    # Previous jobs retain immutable files and their original hashes.
