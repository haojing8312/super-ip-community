"""Offer measured scene ranges to the author; the native planner still approves the result."""
from bisect import bisect_left, bisect_right
from math import ceil, floor


def impossible_final_cut(request):
    """Prove an impossible ending only for a complete native fixed-action catalog."""
    index=request.get('native_scene_index') or {}
    groups=index.get('choices',[])
    units=(request.get('source_unit_index') or {}).get('rows',[])
    if not index.get('complete_native_catalog') or not groups or not units:return None
    rate=request.get('output',{}).get('fps',{})
    if not rate.get('num') or not rate.get('den') or not request.get('full_narration_frames'):return None
    fps=rate['num']/rate['den']
    total=request['full_narration_frames']
    finals=[g for g in groups if not g.get('requires_next') and not g.get('following_frames')]
    if not finals:return None
    starts=set()
    for group in finals:
        duration=group.get('duration') or {}
        if duration.get('maxHoldFrames')!=0 or not duration.get('sourceSeconds'):return None
        length=round(duration['sourceSeconds']*fps)
        if length!=duration.get('minFrames') or not group.get('continuous_motion'):return None
        start=total-length
        if start<0:continue
        if start==0:return None
        if any(not isinstance(u[2],(int,float)) or not isinstance(u[3],(int,float)) for u in units):return None
        if not any(u[2]*fps+1e-7<start<u[3]*fps-1e-7 for u in units):return None
        starts.add(start)
    return {'total_frames':total,'output_fps':fps,'required_final_starts':sorted(starts),
            'final_scenes':[g['id'] for g in finals],'proof':'All permitted endings exceed the source or cut through measured speech.'}


def timing_options(request, *, following_frames=0):
    units=(request.get('source_unit_index') or {}).get('rows',[])
    groups=(request.get('native_scene_index') or {}).get('choices',[])
    rate=request.get('output',{}).get('fps',{})
    total=request.get('full_narration_frames')
    if not groups or not units or len(units)>180 or not total or not rate.get('den') or not rate.get('num'):
        return []
    fps=rate['num']/rate['den']
    boundaries={0:0,total:len(units)}
    for i in range(1,len(units)):
        left,right=units[i-1][3],units[i][2]
        if left is None or right is None:continue
        low,high=max(1,ceil(left*fps-1e-7)),min(total-1,floor(right*fps+1e-7))
        if low>high:continue
        # Wide pauses still expose their endpoints and midpoint without expanding
        # minutes of silence into thousands of equivalent grammar choices.
        for frame in range(low,high+1) if high-low<=40 else (low,(low+high)//2,high):
            boundaries[frame]=i
    frames=sorted(boundaries)
    if len(frames)>600 or len(groups)>100:return []
    costs={0:[(0,())]}
    for start in frames[:-1]:
        previous=costs.get(start)
        if not previous:continue
        for group in groups:
            duration=group.get('duration') or {}
            if not duration.get('sourceSeconds') or type(duration.get('maxHoldFrames')) is not int:continue
            native=round(duration['sourceSeconds']*fps)
            minimum=duration.get('minFrames') or native
            maximum=native+duration['maxHoldFrames']
            if group.get('continuous_motion'):minimum=maximum=native
            lo=bisect_left(frames,start+minimum)
            hi=bisect_right(frames,start+maximum)
            for end in frames[lo:hi]:
                if boundaries[end]<=boundaries[start] or end+group.get('following_frames',0)>total+following_frames:continue
                if end==total and not following_frames and group.get('requires_next'):continue
                key=group['id']
                for cost,path in previous:
                    if len(path)>=18:continue
                    if path:
                        last=path[-1][3]
                        if last and key not in last and key.split(':')[-1] not in last:continue
                    # Prefer complete actions, fewer arbitrary cuts and a legal
                    # gap at a sentence boundary. Contents and scene fit are authored.
                    end_unit=units[boundaries[end]-1][1].rstrip()
                    score=cost+1+abs(end-start-native)/max(1,native)+(0 if end_unit.endswith(('。','！','？','，',',','.')) else .5)
                    rows=costs.setdefault(end,[])
                    if len(rows)>=4 and score>=rows[-1][0]:continue
                    next_path=(*path,(key,start,end,tuple(group.get('requires_next') or ())))
                    rows.append((score,next_path));rows.sort(key=lambda item:item[0])
                    del rows[4:]
    return [[{'scene':key,'first':units[boundaries[start]][0],'last':units[boundaries[end]-1][0],
              'endFrame':end,'durationFrames':end-start} for key,start,end,_ in path]
            for _,path in costs.get(total,[])]
