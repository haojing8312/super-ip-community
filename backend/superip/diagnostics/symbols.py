"""Optional private source-map lookup; never output sourcesContent or names."""
import hashlib
import json
from pathlib import Path
import re

from .safe_io import read_json

ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'


def mapped_position(mapping, line, column):
    source = original_line = original_column = 0
    for number, text in enumerate(mapping.split(';')):
        generated = 0
        best = None
        for segment in text.split(','):
            values = []
            value = shift = 0
            for char in segment:
                digit = ALPHABET.index(char)
                value |= (digit & 31) << shift
                if digit & 32:
                    shift += 5
                    if shift > 35:
                        raise ValueError('mapping_overflow')
                else:
                    values.append(-(value >> 1) if value & 1 else value >> 1)
                    value = shift = 0
            if shift or len(values) not in {0, 1, 4, 5}:
                raise ValueError('mapping_segment')
            if not values:
                continue
            generated += values[0]
            if len(values) >= 4:
                source += values[1]; original_line += values[2]; original_column += values[3]
                if number == line - 1 and generated <= column - 1:
                    best = (source, original_line + 1, original_column + 1)
            elif number == line - 1 and generated <= column - 1:
                best = None
        if number == line - 1:
            return best
    return None


def resolve_locations(directory, version, events):
    root = Path(directory).absolute()
    index, _ = read_json(root, root/'index.json', 2*1024**2)
    if not index or index.get('schema') != 1 or index.get('version') != version:
        return {'status':'version_mismatch_or_unavailable', 'locations':[]}
    locations = []
    seen = set()
    for event in events:
        asset, line, column = (event.get(k) for k in ('resource', 'line', 'column'))
        if (not isinstance(asset, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}\.js', asset)
                or type(line) is not int or type(column) is not int or not 1 <= line <= 10000000 or not 1 <= column <= 10000000
                or (asset,line,column) in seen):
            continue
        seen.add((asset,line,column))
        if len(seen)>32:
            break
        candidates = [e for e in index.get('entries', []) if e.get('name') == 'assets/'+asset+'.map']
        if len(candidates)!=1:
            continue
        entry=candidates[0]
        name=entry.get('private_file')
        if not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9_.-]{1,160}',name):
            continue
        data, info=read_json(root,root/name,16*1024**2)
        if not data or info['status']!='collected':
            continue
        raw=(root/name).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=entry.get('sha256') or len(raw)!=entry.get('bytes') or data.get('version')!=3:
            continue
        try:
            position=mapped_position(data['mappings'],line,column)
            if position is None:
                continue
            source=data['sources'][position[0]].replace('\\','/')
            match=re.fullmatch(r'(?:\.\./)*(?:frontend/)?src/([A-Za-z0-9_/-]+\.(?:ts|tsx|js|jsx))',source)
            if not match or position[1]<1 or position[2]<1:
                continue
            locations.append({'asset':asset,'generated_line':line,'generated_column':column,
                'source':match[1], 'line':position[1], 'column':position[2],
                'certainty':'inferred', 'basis':'version_and_asset_name_with_verified_private_map'})
        except (ValueError,KeyError,TypeError,IndexError):
            continue
    return {'status':'checked', 'locations':locations}
