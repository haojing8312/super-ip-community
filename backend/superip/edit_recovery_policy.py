"""Host-owned bounded experiments for errors outside known adapter vocabularies."""
import hashlib
import json
import re


def parameter_digest(parameters):
    return hashlib.sha256(json.dumps(parameters,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def unknown_parameter_probe(failure):
    if failure.get('step') not in {'plan','prepare','preview','render'}:return False
    if failure.get('code') not in {'runtime_failed','motion_tool_failed','motion_result_invalid'}:return False
    if failure.get('dependency'):return False
    errors=failure.get('error',{}).get('errors',[])
    text='\n'.join(str(row.get('type',''))+': '+str(row.get('message','')) for row in errors if isinstance(row,dict))
    return not re.search(r'PermissionError|FileNotFoundError|ModuleNotFound|ImportError|ENOSPC|ENOENT|ECONN|certificate|access denied|disk full|No space left',text,re.I)
