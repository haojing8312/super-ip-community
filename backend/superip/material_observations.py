"""Turn sampled observations into bounded retrieval windows, never model cut points."""
import math


def parse_observations(value, frames, duration, window, clean_tags):
    if not isinstance(value, dict) or not isinstance(value.get('description'), str) or not value['description'].strip():
        raise ValueError('Missing description')
    observations = value.get('observations')
    if not isinstance(observations, list) or not 1 <= len(observations) <= len(frames):
        raise ValueError('Missing frame observations')
    seen, segments = set(), []
    for observation in observations:
        if not isinstance(observation, dict):
            raise ValueError('Invalid observation')
        index = observation.get('frame_index')
        if type(index) is not int or not 0 <= index < len(frames) or index in seen:
            raise ValueError('Invalid frame identity')
        seen.add(index)
        text = observation.get('description')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('Missing observation description')
        tags = clean_tags(observation.get('tags', []))
        if duration > 0:
            at = frames[index]['time']
            start = window['start'] if index == 0 else (frames[index-1]['time'] + at) / 2
            end = window['end'] if index == len(frames)-1 else (at + frames[index+1]['time']) / 2
            if not all(math.isfinite(x) for x in (start, end, at)) or not 0 <= start < end <= duration:
                raise ValueError('Invalid sample window')
            segments.append({'start': start, 'end': end, 'description': text[:2000], 'tags': tags,
                             'observed_at': at, 'boundary_source': 'sample_midpoints'})
    if len(seen) != len(frames):
        raise ValueError('Some supplied frames were not described')
    return {'description': value['description'][:2000], 'tags': clean_tags(value.get('tags', [])),
            'segments': sorted(segments, key=lambda row: row['start']), 'observations': observations}


def require_direct_vision(model):
    # CodeBuddy's built-in image relay converts inline pixels into ViewImage hints
    # for these families. This tool-free route must never submit them as vision.
    relay = ('hy3', 'hy4', 'glm-5.1', 'glm-5.2', 'glm-5.3', 'deepseek-v4-flash', 'deepseek-v4-pro')
    direct = ('glm-5.3-flash', 'glm-5.3-flashx')
    matches = lambda prefix: model == prefix or model.startswith(prefix + '-')
    if any(matches(p) for p in relay) and not any(matches(p) for p in direct):
        from .media_runner import MediaFailure
        raise MediaFailure('material_vision_model', '当前素材分析模型需要看图工具，无法直接识别采样图。请由管理员选择支持直接图片输入的模型后重新整理。')


def image_review_model():
    """Use the frozen visual policy when a text review override cannot see pixels."""
    from .ai_policies import model_for, policy_version
    from .media_runner import MediaFailure
    visual=model_for('material-analysis.analyze-frames.1','glm-5.3-flash')
    preferred=model_for('motiongit-content.review.1',visual)
    try:
        require_direct_vision(preferred)
    except MediaFailure as exc:
        # A signed administrator override is authoritative. Only the legacy
        # embedded (version zero) text default inherits the visual policy.
        if exc.code!='material_vision_model' or preferred==visual or policy_version('motiongit-content.review.1')>0:
            raise
        require_direct_vision(visual)
        return visual
    return preferred
