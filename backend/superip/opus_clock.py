"""Conservative Ogg Opus playback duration (RFC 7845 sections 4.3 and 5.1).

Only the unambiguous, single-stream, zero-origin layout is corrected. Unknown
metadata stays on the existing validation path; no duration cap is relaxed.
"""
from decimal import Decimal, InvalidOperation
import re


def opus_playback_duration(info):
    try:
        streams=info.get('streams', [])
        if len(streams)!=1 or 'ogg' not in info.get('format', {}).get('format_name', '').split(','):
            return None
        stream=streams[0]
        if (stream.get('codec_type')!='audio' or stream.get('codec_name')!='opus'
                or stream.get('time_base')!='1/48000' or type(stream.get('start_pts')) is not int
                or stream['start_pts']!=0 or Decimal(str(stream.get('start_time',0)))!=0):
            return None
        ticks=stream.get('duration_ts')
        if type(ticks) is not int or ticks<=0:
            return None
        dump=stream.get('extradata')
        if not isinstance(dump,str) or len(dump)>4096:
            return None
        chunks=[]
        for line in dump.splitlines():
            if not line.strip():
                continue
            address,sep,body=line.partition(':')
            if not sep or not re.fullmatch(r'[0-9a-fA-F]{8}',address.strip()):
                return None
            tokens=body.strip().split('  ',1)[0].split()
            if not tokens or any(not re.fullmatch(r'(?:[0-9a-fA-F]{2}){1,2}',v) for v in tokens):
                return None
            chunks.append(bytes.fromhex(''.join(tokens)))
        header=b''.join(chunks)
        if (len(header)<19 or header[:8]!=b'OpusHead' or header[8]!=1
                or header[9] not in (1,2) or header[18]!=0
                or stream.get('channels',header[9])!=header[9]):
            return None
        pre_skip=int.from_bytes(header[10:12],'little')
        raw=Decimal(ticks)/48000
        for value in (info['format']['duration'],stream['duration']):
            seconds=Decimal(str(value))
            if not seconds.is_finite() or abs(seconds-raw)>Decimal(1)/48000:
                return None
        duration=Decimal(ticks-pre_skip)/48000
        return duration if duration>0 else None
    except (AttributeError,KeyError,TypeError,ValueError,InvalidOperation,OverflowError):
        return None
