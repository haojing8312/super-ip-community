"""Address every part of a large native review by its original JSON path."""
import hashlib
import json


def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def evidence_pages(view,limit):
    """Keep whole objects whenever possible, including scene/field identity.

    Only split inside an object that cannot fit. Long string fragments carry
    exact character offsets. Use encoded length (including escaping).
    """
    budget=limit*3//4
    def pieces(path,value):
        item={'path':path,'value':value}
        if len(encode(item))<=budget:
            yield item
        elif isinstance(value,(dict,list)):
            for k,v in (value.items() if isinstance(value,dict) else enumerate(value)):
                yield from pieces([*path,k],v)
        elif isinstance(value,str):
            start=0
            while start<len(value):
                lo,hi=1,min(budget,len(value)-start)
                while lo<hi:
                    size=(lo+hi+1)//2
                    entry={'path':path,'offset':start,'characters':len(value),'value':value[start:start+size]}
                    if len(encode(entry))<=budget:lo=size
                    else:hi=size-1
                entry={'path':path,'offset':start,'characters':len(value),'value':value[start:start+lo]}
                if len(encode(entry))>budget:raise ValueError('Review field path exceeds page budget')
                yield entry
                start+=lo
        else:
            raise ValueError('Review field cannot be represented in the page budget')
    # Keep material from the same native scene together even when the report
    # and the authored brief live under separate top-level fields.
    params=view.get('parameters',{})
    rows=[]
    for owner,section in [(('parameters','brief'),params.get('brief')),
                          (('parameters','timeline'),params.get('timeline')),(('parameters',),params)]:
        if isinstance(section,dict) and isinstance(section.get('segments'),list):
            rows=section['segments']
            break
    entries=pieces([],view)
    if isinstance(rows,list) and rows and isinstance(rows[0],dict):
        scene_ids={r['id']:i for i,r in enumerate(rows) if isinstance(r,dict) and isinstance(r.get('id'),str)}
        grouped={}
        for path,array in [(owner+('segments',),rows),
                           (('review','report','segments'),(view.get('review',{}).get('report') or {}).get('segments',[]))]:
            if not isinstance(array,list):continue
            for i,row in enumerate(array):
                if not isinstance(row,dict):continue
                scene=i if path==owner+('segments',) else scene_ids.get(row.get('segmentId') or row.get('id'))
                if scene is not None:grouped[path+(i,)]=scene
        ancestors={key[:i] for key in grouped for i in range(len(key))}
        def organized(path,value):
            key=tuple(path)
            if key in grouped:
                for entry in pieces(path,value):yield grouped[key],entry
            elif key in ancestors:
                for k,v in (value.items() if isinstance(value,dict) else enumerate(value)):
                    yield from organized([*path,k],v)
            else:
                for entry in pieces(path,value):yield -1,entry
        entries=(entry for _,entry in sorted(organized([],view),key=lambda pair:pair[0]))
    pages=[];page=[];used=0
    for item in entries:
        size=len(encode(item))+1
        if page and used+size>budget:
            pages.append(page);page=[];used=0
        page.append(item);used+=size
    if page:pages.append(page)
    return pages


def review_payloads(view,limit):
    # The common narration and instruction accompany each scene fragment when
    # small enough. They are still reviewed in full at their original paths.
    context={k:view[k] for k in ('source_text','user_instruction') if k in view}
    if len(encode(context))>limit//8:
        context={'source_characters':len(view.get('source_text',''))}
    pages=evidence_pages(view,limit)
    for index,entries in enumerate(pages,1):
        text=encode({'scope':'Review assigned evidence only. Missing fields may belong to other pages. '
                      'Return approved, issues, and a short summary of content, timing, and cross-page concerns.',
                     'part':index,'parts':len(pages),'context':context,'entries':entries})
        if len(text)>limit:raise ValueError('Encoded review page exceeds limit')
        yield text


def scene_outline(view):
    params=view.get('parameters') or {}
    segments=(params.get('brief') or params.get('timeline') or params).get('segments',[])
    outline=[]
    for index,segment in enumerate(segments):
        if isinstance(segment,dict):
            row={k:segment[k] for k in ('id','intent','text','durationFrames','start','end','preferredScenes') if k in segment}
            ownership=segment.get('source_ownership',{})
            for k in ('text','measured_time_range'):
                if k in ownership:row.setdefault(k,ownership[k])
            outline.append({'index':index,**row})
    return outline
