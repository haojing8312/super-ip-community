"""Closed, nested authoring contracts from the native pack's public input paths."""
from copy import deepcopy
from string import Formatter
import re

from jsonschema import Draft202012Validator


def input_paths(scene):
    result=[]
    for slot in scene.get('slots',[]):
        if slot.get('inputPath'):result.append(slot['inputPath'])
        if slot.get('inputTemplate'):
            result.extend(name for _,name,_,_ in Formatter().parse(slot['inputTemplate']) if name)
    for path in result:
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*(?:\.(?:[A-Za-z][A-Za-z0-9_]*|[0-9]+))*',path):
            raise ValueError('Invalid native semantic input path')
    return list(dict.fromkeys(result))


def _infer(value):
    if isinstance(value,dict):
        return {'type':'object','properties':{k:_infer(v) for k,v in value.items()},
                'required':list(value),'additionalProperties':False}
    if isinstance(value,list):
        options=[]
        for item in value:
            schema=_infer(item)
            if schema not in options:options.append(schema)
        return {'type':'array','items':options[0] if len(options)==1 else {'anyOf':options} if options else {}}
    if type(value) is bool:return {'type':'boolean'}
    if type(value) in (int,float):return {'type':'number'}
    return {'type':'string'}


def scene_schema(scene):
    tree={}
    for path in input_paths(scene):
        node=tree
        for part in path.split('.'):node=node.setdefault(part,{})
        node[None]=True
    def build(node,example):
        if None in node:return _infer(example)
        if node and all(k.isdigit() for k in node) and not isinstance(example,dict):
            length=max(map(int,node))+1
            if set(map(int,node))!=set(range(length)):raise ValueError('Native input array indices must be contiguous')
            examples=example if isinstance(example,list) else []
            schemas=[build(node[str(i)],examples[i] if i<len(examples) else '') for i in range(length)]
            return {'type':'array','minItems':length,'maxItems':length,'prefixItems':schemas,'items':False}
        # Native traversal also supports objects containing numeric string keys
        # alongside named fields (e.g. cards.heading and cards.0.label).
        example=example if isinstance(example,dict) else {}
        return {'type':'object','properties':{k:build(v,example.get(k,'')) for k,v in node.items()},
                'required':list(node),'additionalProperties':False}
    return build(tree,scene.get('inputExample',{}))


def validate_inputs(scene,inputs):
    errors=sorted(Draft202012Validator(scene_schema(scene)).iter_errors(inputs),key=lambda e:str(list(e.path)))
    if errors:
        messages=['inputs'+''.join('.'+str(p) for p in e.path)+': '+e.message for e in errors[:12]]
        raise ValueError('Scene '+scene['id']+' semantic inputs invalid: '+'; '.join(messages)+
                         '. Use nested objects/arrays; slots without inputPath/inputTemplate are host-bound, not inputs.')
    return deepcopy(inputs)


def author_contract(scene):
    return {'inputs_schema':scene_schema(scene),
            'host_bound_slots':[s['id'] for s in scene.get('slots',[]) if not s.get('inputPath') and not s.get('inputTemplate')],
            'rule':'Supply only inputs_schema fields as nested JSON. Dotted inputPath names describe traversal, not literal keys. Never author host_bound_slots.'}
