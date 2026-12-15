"""Bounded error facts shared by editing adapters; recovery stays host-owned."""
from __future__ import annotations

import hashlib
import json
import re

from .diagnostics.error_details import redact_error


def encoder_pipe_closed(raw):
    return bool(re.search(r'^Render failed: write (?:EOF|EPIPE)\s*$',raw,re.MULTILINE))


def native_export_lock_conflict(raw):
    return any('[Errno 17] File exists:' in line and
               re.search(r"""[/\\]+project[/\\]+exports[/\\]+\.render\.lock['"]\s*$""", line)
               for line in raw.splitlines())


def native_parameter_reason(raw):
    """Recognize explicit template validation, never arbitrary stdout or source dumps."""
    lines=raw.splitlines()
    for line in lines:
        if line.startswith('Error: DISPLAY_LAYOUT: ') and len(line)<1000000:
            try:measurements=json.loads(line.removeprefix('Error: DISPLAY_LAYOUT: '))
            except ValueError:continue
            if isinstance(measurements,list):
                over=[f"{r['field']} measures {r['actual']}px, limit {r['limit']}px" for r in measurements
                      if isinstance(r,dict) and r.get('fits') is False and r.get('unit')=='px'
                      and re.fullmatch(r'[\w.\[\]-]{1,100}',str(r.get('field','')))
                      and type(r.get('actual')) in (int,float) and type(r.get('limit')) in (int,float)]
                if over:return 'Native display text exceeds measured carriers: '+'; '.join(over[:20])+'. Shorten the listed labels and keep the current source meaning.'
    if 'MotionGit console split-root: Native plan has unresolved problems' in raw:
        from .motiongit_helper import json_result
        from .media_runner import MediaFailure
        try:report=json_result(raw)
        except MediaFailure:report={}
        if report.get('status')=='blocked' and isinstance(report.get('problems'),list):
            reasons=[redact_error(p) for p in report['problems'][:12] if isinstance(p,str) and p.strip()]
            if reasons:return 'Native plan blocked: '+'; '.join(reasons)[:2400]
    for index,line in enumerate(lines):
        if len(line)>1200:
            continue
        match=re.fullmatch(r'(?:MotionGit split-root: Input missing or outside declared root|MotionGit Canvas: Missing user photo input): (.+)',line.strip())
        if match:
            # A native authored file reference was rejected, not a license to
            # search outside the input root. Keep private filesystem paths out.
            name=match[1]
            logical=name if re.fullmatch(r'(?:assets/|inputs/)?[\w.-]{1,90}',name) else '[file]'
            return f'Unavailable authored file {logical}. Use available_files and the selected scene contract. Replace example-only media references; preserve host-bound files.'
        match=re.fullmatch(r'MotionGit Canvas: ([\w-]{1,64}): duration is shorter than the native scene',line.strip())
        if match:
            return f'{match[1]}: duration is shorter than the native scene. Use a compatible scene or move the cut within the measured narration.'
        match=re.fullmatch(r'MotionGit Canvas: ([\w-]{1,64}): no reviewed settled hold',line.strip())
        if match:
            return f'{match[1]} has no reviewed settled hold. Keep its original native duration; put any extra frames only in scenes with a declared hold.'
        if line.strip()=='MotionGit Canvas: Brand artwork must be a current relative assets/user path':
            return 'Brand artwork must use a current supplied file. For a file-free mark choose the documented native vector or text mode, or omit an optional mark; do not invent a file.'
        if line.strip()=='MotionGit Canvas: Explicit procedural sky, sun and hills required':
            return 'Procedural media needs all sky, sun and hill colors required by CURRENT-MEDIA.md. Alternatively bind all four roles explicitly to available real assets in every declared layout, reusing a supplied file when permitted.'
        match=re.fullmatch(r'MotionGit (?:console )?split-root: ([\w-]+): provide the authorized ([\w-]+) image for this group',line.strip())
        if match:
            return f'{match[1]} requires an authorized {match[2]} image. Bind a supplied matching image or choose a scene that does not require this material.'
        if line.strip()=='Error: render: 时间轴不合格：':
            fields=[]
            for detail in lines[index+1:index+17]:
                match=re.fullmatch(r'\s*-\s+([\w.\[\]-]{1,160}[：:]\s*[^\r\n]{1,180})',detail)
                if not match:break
                fields.append(redact_error(match[1]))
            if fields:return '时间轴不合格：'+'；'.join(fields)
        if re.fullmatch(r'MotionGit console split-root: durationSeconds must identify an exact \d+fps frame count',line.strip()):
            return line.strip()
        match=re.fullmatch(r'MotionGit (?:console split-root|split-root|Canvas): (\$[\w.\[\]-]*: .{1,1000})',line.strip())
        if match and re.search(r'must match|missing fields|unknown fields|is required|expected (?:string|number|array|object)',match[1],re.I):
            return redact_error(match[1])
        match=re.fullmatch(r'MotionGit (?:console split-root|split-root|Canvas): ([\w.:-]{1,90}: [^\r\n]{1,700})',line.strip())
        if match and re.search(r'\b(?:following frames|settled hold|native scene|scene duration|reading hold|text capacity|motion window|cue order)\b',match[1],re.I):
            return redact_error(match[1])
        match=re.fullmatch(r'MotionGit (?:console )?split-root: (Caption \d+ .{1,90} crosses the group boundary at .{1,650})',line.strip())
        if match:return redact_error(match[1])
        if line.strip() in {'Error: VOICE_TOO_SHORT_FOR_DECLARED_DURATION',
                            'ValueError: 原声区间不足或与场景总帧数不符，禁止变速补足'}:
            return line.strip()+'。按实测原声时长和输出帧率规划镜头；不要变速、循环或裁掉原声。'
        match=re.fullmatch(r'ValueError: ((?:needs-binding:|Text exceeds provisional capacity:) [\w ,.-]{1,180})',line.strip())
        if match:return redact_error(match[1])
        match=re.fullmatch(r'page\.evaluate: Error: Explicit text line exceeds its expression width: (.{1,240})',line.strip())
        if match:
            return 'Explicit text line exceeds its expression width: '+redact_error(match[1])+'. Shorten this label or use a permitted explicit line break.'
        match=re.fullmatch(r'page\.evaluate: (?:Error: ){1,2}needs-binding: (.{1,250})',line.strip())
        if match:return 'needs-binding: '+redact_error(match[1])
        if line.strip()=='page.evaluate: Error: prompt does not finish before attachments':
            return 'The visible prompt does not finish before the attachment animation. Shorten the authored prompt text while preserving the claim, or choose a declared longer reading window.'
        if line.startswith('page.waitForFunction: Error: Caption exceeds 2 readable lines;'):
            return 'The caption exceeds two readable lines. Use the measured phrase subtitle binding and its cut frames. Do not change speech timing.'
        if line.strip()=='ValueError: 原文归属引用缺少对应SRT':
            return '原文归属引用缺少对应SRT。使用绑定的字幕文件中的实际序号，不得编造归属。'
        if line.strip()=='ValueError: 图解落点键不符':
            return '图解落点键不符。请按所选场景的原生合同填写 cues 键，并核对对象 ID。'
        match=re.fullmatch(r'(?:ValueError: )?((?:PRESENTER_TOO_SHORT|DURATION_NUMBER_REQUIRED|DURATION_MISMATCH|READING_DURATION_FRAME_ALIGNMENT_REQUIRED)(?:: [^\r\n]+)?)',line.strip())
        if match:
            return redact_error(match[1])
        match=re.fullmatch(r'(?:ValueError: )?(NARRATED_STORY: .+)',line.strip())
        if match:
            return redact_error(match[1])
        match=re.fullmatch(r'(?:[\w.]+:\s*)?(?:Error|ValueError): ((?:CAPTION_TYPOGRAPHY|CAPTION_READABLE_LINES|NARRATION_ALIGNMENT_REQUIRED): .+)',line.strip())
        if match:return redact_error(match[1])
    return ''


def failure_facts(stage, error, parameters=None):
    code=error.code
    reason=error.details.get('validation','')
    category=('parameter_contract' if code=='motion_parameters_invalid' else
              'content_review' if code in {'motion_plan_rejected','motion_review_failed'} else
              'integrity' if code in {'motion_checkpoint_changed','motion_content_invalid','motion_inputs_changed',
                                     'asset_changed','speech_source_changed','input_changed','effect_changed','adu_frame_clock_mismatch','edit_output_coverage'} else
              'media_contract' if code in {'motion_presenter_frames','edit_video_coverage','edit_audio_coverage','edit_video_missing','edit_clock_unavailable','edit_clock_invalid','adu_media_clock_unsupported'} else
              'capability' if code in {'motion_request_unsupported','motion_presenter_unsupported'} else
              'environment' if error.details.get('dependency') or code=='motion_output_save_failed' else 'unknown')
    facts={'schema':'edit-execution-error/2','stage':stage,'category':category,'code':code,
           'message':redact_error(error.message),'validation':redact_error(reason) if reason else '',
           'exit_code':error.details.get('exit_code')}
    # Fingerprints use complete private parameters, but only their digest leaves the host.
    identity={'stage':stage,'code':code,'reason':facts['validation'] or facts['message'],'parameters':parameters}
    facts['fingerprint']=hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()
    facts['allowed_actions']=['inspect_failure']
    if category in {'parameter_contract','content_review'}:facts['allowed_actions']+=['submit_parameters']
    elif category=='environment' and error.details.get('dependency',{}).get('retryable'):facts['allowed_actions']+=['recover_dependencies']
    return facts
