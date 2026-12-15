"""Validate authored durations against measured media before native execution."""
from __future__ import annotations
import math
import re
from fractions import Fraction
from jsonschema.exceptions import ValidationError
from .edit_media_clock import rational


def duration_contract(schema, guide, output, info):
    """Use a declared dynamic parameter; do not infer duration from field names.

    Fixed native sequences and templates without a declared parameter retain
    their own contract. Scene choices and reading holds remain model-authored.
    """
    spec = guide.get('duration') or {}
    path = spec.get('param')
    if (spec.get('policy') not in ('range', 'fit-content', 'fit-voiceover') or output.get('durationPolicy') == 'fixed'
            or not isinstance(path, str) or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,7}', path)):
        return None
    parts = path.split('.')
    field = schema
    for part in parts:
        field = field.get('properties', {}).get(part, {})
        if not isinstance(field, dict):return None
    if field.get('type') not in ('number', 'integer'):return None
    fps = output.get('fps') or {}
    if type(fps.get('num')) is not int or type(fps.get('den')) is not int or fps['num'] <= 0 or fps['den'] <= 0:
        return None
    rate = Fraction(fps['num'], fps['den'])
    span = rational((info.get('media_clock') or {}).get('duration_q', info['duration']))
    if span <= 0:return None
    frame = 1 / rate
    tolerance = max(frame, Fraction(1, 50))
    # This is a coverage window, not authorization to stretch audio, loop the
    # presenter, or change original word timestamps. Native checks still run.
    return {'parameter': parts, 'source_seconds': float(span),
            'minimum_seconds': float(max(Fraction(0), span - tolerance)),
            'maximum_seconds': float(span + frame),
            'preferred_seconds': float(Fraction(math.ceil(span * rate), 1) / rate),
            'fps': str(rate), 'policy': 'Complete supplied media; at most one output frame of tail hold; no audio retiming.'}


def validate_duration(values, contract):
    if not contract:return
    value = values
    for part in contract['parameter']:
        if not isinstance(value, dict) or part not in value:return  # Schema owns required/type errors.
        value = value[part]
    if type(value) not in (int, float) or not math.isfinite(value):return
    if contract['minimum_seconds'] - .000002 <= value <= contract['maximum_seconds'] + .000002:return
    raise ValidationError(
        f"Authored duration {value} seconds does not cover the measured media within its available bounds "
        f"({contract['minimum_seconds']:.9f}..{contract['maximum_seconds']:.9f} seconds; "
        f"preferred frame-aligned duration {contract['preferred_seconds']:.9f}). "
        "Choose complete native units that fit, using only explicitly supported reading holds to fill the remaining time. "
        "Keep the original audio, presenter and timestamps; do not stretch or loop them. "
        "The declared native duration must still equal the selected units and holds.",
        path=contract['parameter'])


def subtitle_cut_contract(rows, fps, total):
    """Legal absolute cut frames between whole, measured subtitles."""
    cuts=[]
    for index,(left,right) in enumerate(zip(rows,rows[1:])):
        first=math.ceil(left['end']*fps-1e-7)
        last=math.floor(right['start']*fps+1e-7)
        if first<=last:cuts.append({'after_caption':index+1,'first_frame':first,'last_frame':last})
    return {'fps':fps,'total_frames':total,'cuts':cuts,
            'rule':'Choose cuts inside these inclusive ranges. Use differences of absolute cuts for segment.durationFrames, and finish exactly at total_frames.'}


def validate_subtitle_cuts(segments, contract):
    if not isinstance(segments,list) or not segments:return
    end=0
    for i,segment in enumerate(segments):
        frames=segment.get('durationFrames') if isinstance(segment,dict) else None
        if type(frames) is not int or frames<=0:return  # Schema/native validator names the missing field.
        end+=frames
        if i<len(segments)-1 and not any(c['first_frame']<=end<=c['last_frame'] for c in contract['cuts']):
            raise ValidationError(f'Frame {end} crosses an original subtitle. Use a cut in subtitle_cut_frames, then recompute consecutive durations.',
                                  path=['segments',i,'durationFrames'])
    if end!=contract['total_frames']:
        raise ValidationError(f"Scene durations sum to {end} frames; the complete source requires {contract['total_frames']}.",path=['segments'])
