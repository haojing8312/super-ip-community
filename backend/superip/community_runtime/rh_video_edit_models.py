"""Fixed standard video-edit contracts, independent of tenant activation."""
def register_video_edit_models(register, string, slot, models):
    specs = [
        ('rh-wan22-character-replace', '/openapi/v2/rhart-video/wan2.2/character-motion-transfer', {},
         [slot('image', 'image'), slot('video', 'video')], '替换视频人物', .1, 30),
        ('rh-wan27-video-edit', '/openapi/v2/alibaba/wan-2.7/video-edit',
         {'prompt': string(5000), 'resolution': string(5, '720P', ['720P']),
          'duration': string(1, '0', ['0']), 'aspectRatio': string(5, '9:16', ['16:9','9:16','1:1','4:3','3:4']),
          'promptExtend': {'type':'boolean','default':False}},
         [slot('videoUrl','video'),slot('imageUrls','image',1,3)], '替换人物或商品', 2, 10),
        ('rh-kling-o3-pro-video-edit', '/openapi/v2/kling-video-o3-pro/video-edit',
         {'prompt': string(2500), 'keepOriginalSound': {'type':'boolean','default':True}},
         [slot('videoUrl','video'),slot('imageUrls','image',1,4)], '视频画面编辑', 3, 10),
    ]
    for code,endpoint,parameters,assets,label,minimum,maximum in specs:
        for spec in assets:
            if spec['kind']=='video':
                spec.update(min_duration_seconds=minimum,max_duration_seconds=maximum,allowed_mime_types=['video/mp4'])
        if code=='rh-wan22-character-replace':
            for spec in assets: spec['max_size']=10*1024*1024
            next(s for s in assets if s['kind']=='image')['allowed_mime_types']=['image/jpeg','image/png']
        register(code,'video_transform',endpoint,parameters,assets,['video'],notes=[
            'Wan2.2 SELF-owned live SKU paramKey is imageUrl/videoUrl with URLs; July Apifox node-key sample is stale.',
            'Source duration must be preserved; long references require explicit bounded segments.',
            'First release deliberately offers Wan2.7 720P only; Kling official price metadata requires 3..10 second input.',
            'Official RunningHub API/registry inspected 2026-10-15; provider quality and entitlement require live samples.'])
        models[code]['display_name']=label
