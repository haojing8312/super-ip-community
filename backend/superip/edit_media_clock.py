"""Track-level media facts and bounded conversion/coverage contracts for editing."""
from fractions import Fraction
from pathlib import Path
import json
import math
import subprocess

from .media_runner import MediaFailure, child_options, media_input_path


def rational(value):
    result=Fraction(str(value))
    if result.denominator==0:raise ValueError('Invalid clock')
    return result


def facts(metadata):
    from .opus_clock import opus_playback_duration
    opus_duration=opus_playback_duration(metadata)
    tracks={}
    for stream in metadata.get('streams',[]):
        kind=stream.get('codec_type')
        if kind not in {'video','audio'} or kind in tracks:continue
        base=rational(stream.get('time_base','1/1000000'))
        start=(rational(stream['start_pts'])*base if stream.get('start_pts') not in (None,'N/A')
               else rational(stream.get('start_time') or 0))
        duration=(rational(stream['duration_ts'])*base if stream.get('duration_ts') not in (None,'N/A')
                  else rational(stream.get('duration')))
        if kind=='audio' and opus_duration is not None:duration=rational(opus_duration)
        if duration<=0:raise ValueError('Missing track duration')
        rate=stream.get('avg_frame_rate') or stream.get('r_frame_rate') or '0/1'
        tracks[kind]={'start':float(start),'duration':float(duration),'end':float(start+duration),
            'start_q':str(start),'duration_q':str(duration),'time_base':str(base),
            'duration_evidence':stream.get('_clock_evidence','stream_ticks' if stream.get('duration_ts') not in (None,'N/A') else 'stream_decimal'),
            'rate':rate,'nominal_rate':stream.get('r_frame_rate'),'frames':stream.get('nb_frames'),
            'sample_rate':stream.get('sample_rate'),'codec':stream.get('codec_name')}
    if not tracks:raise ValueError('No timed tracks')
    origin=min(rational(t['start_q']) for t in tracks.values())
    end=max(rational(t['start_q'])+rational(t['duration_q']) for t in tracks.values())
    return {'schema':'edit-media-clock/1','tracks':tracks,'origin':float(origin),'origin_q':str(origin),
            'duration':float(end-origin),'duration_q':str(end-origin),
            'container_duration':metadata.get('format',{}).get('duration')}


def probe(path,ffprobe):
    try:
        result=subprocess.run([ffprobe,'-v','error','-show_streams','-show_format','-show_data','-of','json',media_input_path(Path(path))],
            capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=60,**child_options())
        if result.returncode:raise ValueError('Probe failed')
        metadata=json.loads(result.stdout)
        missing=[s for s in metadata.get('streams',[]) if s.get('codec_type') in {'video','audio'}
                 and (s.get('codec_name')=='mp3' or s.get('duration_ts') in (None,'N/A') and s.get('duration') in (None,'N/A'))]
        if missing:
            packets=subprocess.run([ffprobe,'-v','error','-show_packets','-show_entries','packet=stream_index,pts,duration,side_data_list',
                '-of','json',media_input_path(Path(path))],capture_output=True,text=True,encoding='utf-8',timeout=60,**child_options())
            if packets.returncode:raise ValueError('Packet clock unavailable')
            spans={}
            indexed={s['index']:s for s in metadata['streams']}
            for packet in json.loads(packets.stdout).get('packets',[]):
                if packet.get('pts') in (None,'N/A'):continue
                index=packet['stream_index'];start=rational(packet['pts']);end=start+rational(packet.get('duration') or 0)
                stream=indexed[index]
                if stream.get('codec_type')=='audio' and stream.get('sample_rate'):
                    for side in packet.get('side_data_list',[]):
                        if side.get('side_data_type')=='Skip Samples':
                            sample_tick=1/(rational(stream['sample_rate'])*rational(stream['time_base']))
                            start+=rational(side.get('skip_samples',0))*sample_tick
                            end-=rational(side.get('discard_padding',0))*sample_tick
                if end<=start:continue
                old=spans.get(index,(start,end));spans[index]=(min(start,old[0]),max(end,old[1]))
            for stream in missing:
                start,end=spans[stream['index']];stream.update(start_pts=str(start),duration_ts=str(end-start),_clock_evidence='packet_pts_after_skip_discard')
        return facts(metadata)
    except (ValueError,TypeError,KeyError,ZeroDivisionError,OSError,subprocess.TimeoutExpired) as exc:
        raise MediaFailure('edit_clock_unavailable','无法核对音视频各轨的时间信息，原素材已保留。',details={'clock_error':type(exc).__name__}) from exc


def frame_grid(clock,duration,fps):
    rate=rational(fps);requested=rational(duration)
    if rate<=0 or requested<=0:raise MediaFailure('edit_clock_invalid','剪辑时间参数无效。')
    span=rational(clock['duration_q']);video=clock['tracks'].get('video')
    if not video:raise MediaFailure('edit_video_missing','本次素材没有可用的视频轨。')
    # Decimal container metadata rounds at microseconds; snap only that proven
    # numerical discrepancy, never a genuine missing part of speech/video.
    if abs(requested-span)<=Fraction(2,1000000):requested=span
    origin=rational(clock['origin_q']);start=rational(video['start_q'])-origin
    end=start+rational(video['duration_q']);frame=1/rate
    if start>frame+Fraction(2,1000000) or requested-end>frame+Fraction(2,1000000):
        raise MediaFailure('edit_video_coverage','人物视频没有覆盖完整口播，原素材和结果已保留。',
            details={'requested_seconds':float(requested),'video_start':float(start),'video_end':float(end),'target_fps':str(rate)})
    count=math.ceil(requested*rate)
    if Fraction(count,1)/rate-end>frame+Fraction(2,1000000):
        raise MediaFailure('edit_video_coverage','目标视频网格超出允许的片尾保持范围，原素材已保留。',
            details={'target_frames':count,'video_end':float(end),'target_fps':str(rate)})
    return {'frames':count,'fps':str(rate),'duration':float(requested),'duration_q':str(requested),'video_offset_seconds':float(start),
            'output_duration':float(Fraction(count,1)/rate),'max_tail_hold_seconds':float(frame),
            'source_clock':clock,'policy':'complete coverage; at most one output frame of verified tail hold; no audio retiming'}


def validate_coverage(clock,required_seconds,*,fps=30,require_audio=True):
    required=rational(required_seconds);rate=rational(fps)
    if required<=0 or rate<=0:raise MediaFailure('edit_clock_invalid','成片校验缺少有效的目标时间。')
    tolerance=max(1/rate,Fraction(1,50))+Fraction(2,1000000)
    for kind in ('video','audio') if require_audio else ('video',):
        track=clock['tracks'].get(kind)
        if not track or rational(track['start_q'])>tolerance or rational(track['start_q'])+rational(track['duration_q'])+tolerance<required:
            raise MediaFailure('edit_output_coverage','成片的画面或声音没有覆盖完整时间轴，已有结果已保留。',
                details={'track':kind,'required_seconds':float(required),'measured':track,'tolerance_seconds':float(tolerance)})
    return clock


def verify_output(path,ffprobe,required_seconds,*,fps=30):
    return validate_coverage(probe(path,ffprobe),required_seconds,fps=fps)


def narration_mix(has_template_audio):
    """Mix through the caller's explicit output duration, even if SFX ends early."""
    if has_template_audio:
        return '[1:a]apad[voice];[0:a][voice]amix=inputs=2:duration=longest:normalize=0[a]'
    return '[1:a]apad[a]'
