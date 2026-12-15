"""Versioned RunningHub model contracts. No tenant is enabled by this catalog.

Node mappings were independently implemented against the read-only reference
runninghub.js. source_only means no provider account/workflow live verification.
"""
from copy import deepcopy

OPERATIONS = frozenset(("image_generate", "image_edit", "audio_generate", "audio_transform",
                        "video_generate", "video_transform", "media_analyze"))
MODELS = {}


def string(limit=2000, default=None, choices=None, minimum=1):
    value = {"type": "string", "minLength": minimum, "maxLength": limit}
    if default is not None: value["default"] = default
    if choices is not None: value["enum"] = choices
    return value


def number(low, high, default, integer=False):
    return {"type": "integer" if integer else "number", "minimum": low, "maximum": high, "default": default}


def slot(name, kind, minimum=1, maximum=1):
    return {"slot": name, "kind": kind, "min_count": minimum, "max_count": maximum,
            "max_size": 20*1024*1024 if kind=="image" else 30_000_000}


def register(code, operation, endpoint, parameters, assets, outputs, nodes=None, notes=None):
    workflow = endpoint.isdigit()
    if workflow: endpoint = "/openapi/v2/run/ai-app/" + endpoint
    if nodes is not None:
        parameters = {**parameters, "instanceType": string(10, "default", ["default", "plus", "ultra"])}
    MODELS[code] = {"model_code": code, "operation": operation, "provider_code": "runninghub",
        "parameter_schema": {"type": "object", "properties": parameters,
            "required": [k for k,v in parameters.items() if "default" not in v], "additionalProperties": False},
        "asset_slots": assets, "output_kinds": outputs, "source_validation_status": "source_only",
        "live_verified": False, "enabled": False, "implementation_status": "implemented",
        "notes": notes or [], "endpoint": endpoint, "nodes": nodes}


RATIOS = ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
RATIO = string(5, "16:9", RATIOS)
PROMPT = string(2000)
DIM = lambda default: number(64, 2048, default, True)
FPS = number(1, 60, 25, True)
SECONDS = number(0, 100, 0)
# A node source is p:param, a:slot[:index][:url|relative|name], c:constant or x:derived.
N = lambda node, field, source: (str(node), field, source)
S = lambda name, kind="image", minimum=1, maximum=1: slot(name,kind,minimum,maximum)

for code, endpoint in (("rh-seedream-v5-t2i", "text-to-image"), ("rh-seedream-v5-i2i", "image-to-image")):
    register(code,"image_generate" if endpoint=="text-to-image" else "image_edit",
        "/openapi/v2/seedream-v5-pro/"+endpoint,
        {"prompt":string(20000,minimum=5),"width":number(1024,2048,1024,True),"height":number(1024,2048,1024,True),
         "resolution":string(2,"2k",["2k"]),"outputFormat":string(4,"jpeg",["jpeg","png"])},
        [] if endpoint=="text-to-image" else [S("imageUrls",maximum=10)],["image"])
for code, endpoint, extra in (("rh-gpt-image-2","rhart-image-g-2",{"resolution":string(2,"1k",["1k","2k","4k"])}),
                              ("rh-flash-lite-image","rhart-image-n-g31-flash-lite",{})):
    register(code,"image_generate","/openapi/v2/"+endpoint+"/text-to-image",
        {"prompt":string(20000,minimum=5),"aspectRatio":string(5,"1:1",RATIOS),**extra},[],["image"])

# RunningHub API doc api-448183227, inspected 2026-10-12. This is the same
# channel as rh-gpt-image-2, not the distinct -official endpoint.
register("rh-gpt-image-2-edit","image_edit","/openapi/v2/rhart-image-g-2/image-to-image",
    {"prompt":string(20000),
     "aspectRatio":string(5,"1:1",["1:1","2:3","3:2","4:5","5:4","4:3","3:4","16:9","9:16","21:9","9:21","2:1","1:2","3:1","1:3"]),
     "resolution":string(2,"1k",["1k","2k","4k"])},[S("imageUrls",maximum=10)],["image"],
    notes=["Reference images are required. Provider documents JPG/PNG; product input limit remains 20 MiB each.",
           "Requested 2k/4k resolution is not guaranteed by this channel; actual result dimensions must be inspected."])
register("rh-minimax-speech","audio_generate","/openapi/v2/rhart-audio/text-to-audio/voice-clone",
    {"text":string(10000),"accuracy":{**number(0,1,.7),"multipleOf":.1},
     "model":string(40,"speech-02-hd",["speech-02-hd","speech-02-turbo","speech-2.5-hd-preview","speech-2.5-turbo-preview","speech-2.6-hd","speech-2.6-turbo","speech-2.8-turbo","speech-2.8-hd"]),
     "need_noise_reduction":{"type":"boolean","default":False},
     "need_volume_normalization":{"type":"boolean","default":False},
     "language_boost":string(20,"auto",["Chinese","Chinese,Yue","English","Arabic","Russian","Spanish","French","Portuguese","German","Turkish","Dutch","Ukrainian","Vietnamese","Indonesian","Japanese","Italian","Korean","Thai","Polish","Romanian","Greek","Czech","Finnish","Hindi","auto"])},[S("audio","audio")],["audio"],
    notes=["The provider creates a persistent voice record. Core assigns a private per-job ID; members cannot set or reuse it. No deletion API is integrated.", "Official request schema api-448183274 inspected 2026-10-12; no native speed, pitch, or emotion parameter."])
# 4303 characters / 724 seconds verified in one supplier task on 2026-10-22.
# 12000 is the existing client request bound, not a claimed provider limit.
register("rh-indextts2","audio_generate","1965614643077070850",{"text":string(12000)},
    [S("audio","audio"),S("emotionAudio","audio",0)],["audio"],
    [N(13,"audio","a:audio"),N(14,"value","p:text"),N(15,"audio","x:emotion_audio")])
# The original IndexTTS2 binding above is intentionally unchanged.
# One 4303-character supplier sample verified 2026-10-25; tenant activation,
# pricing and end-to-end member validation remain separate from registration.
register("rh-indextts25","audio_generate","2087887153815711745",{"text":string(12000)},
    [S("audio","audio")],["audio"],
    [N(2,"audio","a:audio"),N(6,"prompt","p:text"),N(4,"language","c:ZH")],
    notes=["Chinese long-text workflow 2087829803192901634; duration_factor=1. No separate emotion input is exposed.",
           "12000 Unicode characters is the existing request bound, not a tested model maximum."])
MODELS["rh-indextts25"]["parameter_schema"]["properties"]["instanceType"]=string(10,"default",["default"])
register("rh-voice-transfer","audio_transform","2066748890128412673",{},
    [S("sourceAudio","audio"),S("targetVoice","audio")],["audio"],
    [N(2,"audio","a:sourceAudio:0:relative"),N(3,"audio","a:targetVoice:0:relative")])
register("rh-dialect-speech","audio_generate","1984471827265306626",
    {"text":string(2000),"dialect":string(7,"sichuan",["sichuan"])},[S("audio","audio")],["audio"],
    [N(40,"audio","a:audio"),N(47,"prompt","p:text"),N(65,"prompt","p:dialect")],
    notes=["Only sichuan is present as a confirmed source value; henan/yue are unverified and rejected."])
register("rh-multidialect-speech","audio_generate","2041429419167846402",{"text":string(2000)},
    [S("audio","audio")],["audio"],[N(4,"audio","a:audio"),N(11,"prompt","p:text")],
    notes=["Dialect coverage claims have not been verified."])
register("rh-minimax-t2v","video_generate","2084109189609246721",
    {"prompt":PROMPT,"aspectRatio":RATIO,"durationSeconds":number(5,15,5,True)},[],["video"],
    [N(4,"aspect_ratio","p:aspectRatio"),N(4,"width","x:ratio_width"),N(4,"height","x:ratio_height"),
     N(4,"duration_seconds","p:durationSeconds"),N(5,"prompt","p:prompt")])
register("rh-minimax-i2v","video_generate","2084087262228336642",
    {"prompt":PROMPT,"durationSeconds":number(5,15,5,True),"aspectIndex":{**string(1,"6",["1","2","3","4","5","6"]),"title":"画面比例"}},
    [S("image")],["video"],[N(4,"image","a:image:0:file"),N(6,"duration_seconds","p:durationSeconds"),
     N(24,"select","p:aspectIndex"),N(7,"prompt","p:prompt")],notes=["Provider schema inspected 2026-10-17: 6=auto,5=16:9,4=9:16,3=4:3,2=3:4,1=1:1. Original frozen index=3 remains valid."])
# MiniMax's model APIs are distinct from the reference FL2VA open-source workflows.
for code, endpoint, image in (("rh-minimax-hailuo23-t2v", "/openapi/v2/minimax/hailuo-2.3/t2v-standard", False),
                              ("rh-minimax-hailuo23-fast-i2v", "/openapi/v2/minimax/hailuo-2.3-fast/image-to-video", True)):
    register(code,"video_generate",endpoint,
        {"prompt":PROMPT,"enablePromptExpansion":{"type":"boolean","default":True},"duration":string(2,"6",["6","10"])},
        [S("image")] if image else [],["video"])
    MODELS[code]["display_name"]="MiniMax 海螺 2.3 · " + ("极速图生视频" if image else "文生视频")
MODELS["rh-minimax-i2v"]["display_name"]="MiniMax H3 FL2VA · 图生视频工作流"
MODELS["rh-minimax-t2v"]["display_name"]="MiniMax H3 FL2VA · 文生视频工作流"
for code in ("rh-minimax-t2v", "rh-minimax-i2v"):
    MODELS[code]["parameter_schema"]["properties"]["instanceType"]["default"] = "plus"
    for key, title in (("durationSeconds", "时长（秒）"), ("instanceType", "运行规格"), ("aspectRatio", "画面比例")):
        if key in MODELS[code]["parameter_schema"]["properties"]:
            MODELS[code]["parameter_schema"]["properties"][key]["title"] = title

for code, app, frames in (("rh-fast-t2v","2099372271352762369",False),("rh-fast-frames","2099372568468873217",True)):
    node=1 if frames else 4
    params={"prompt":string(4000),"resolution":string(4,"768p",["480p","768p"]),"duration":number(5,15,5,True)}
    nodes=[N(node,"resolution","p:resolution"),N(node,"duration","p:duration"),N(node,"prompt","p:prompt")]
    if not frames:params["aspectRatio"]=RATIO;nodes.append(N(node,"aspectRatio","p:aspectRatio"))
    else:nodes += [N(2,"image","a:firstImage:0:file"),N(3,"image","a:lastImage:0:file:None")]
    register(code,"video_generate",app,params,[S("firstImage"),S("lastImage",minimum=0)] if frames else [],["video"],nodes)
register("rh-first-last-video","video_generate","2097196800649285633",
    {"prompt":string(8000),"durationSeconds":number(1,30,10,True)},[S("firstImage"),S("lastImage")],["video"],
    [N(136,"image","a:firstImage:0:file"),N(137,"image","a:lastImage:0:file"),N(133,"value","p:durationSeconds"),N(134,"text","p:prompt")])
register("rh-video-swap","video_transform","2064897402716381185",
    {"personCount":number(1,2,1,True),"targetText":string(200,"person"),"durationSeconds":number(1,35,7,True),"maxSide":number(256,2048,912,True),"fps":number(1,60,30,True)},
    [S("video","video"),S("role1Image"),S("role2Image",minimum=0)],["video"],
    [N(2,"video","a:video:0:relative"),N(110,"value","p:personCount"),N(68,"image","a:role1Image"),N(77,"image","x:role2"),
     N(85,"value","p:durationSeconds"),N(88,"value","p:maxSide"),N(117,"text","p:targetText"),N(86,"value","p:fps")])
for code,app,im,au,sec,off,pr,dim in (("rh-ltx23-avatar","2031016553440878594",444,1755,1583,1776,1624,1606),
                                     ("rh-ltx-avatar","2084928307514142722",209,215,212,229,214,213)):
    params={"seconds":SECONDS,"audioOffset":number(0,100,0),"prompt":string(2000,"人物面向镜头自然说话"),"maxSide":number(256,1536,1024,True)}
    nodes=[N(im,"image","a:image"),N(au,"audio","a:audio:0:relative"),N(sec,"value","p:seconds"),N(off,"value","p:audioOffset"),N(pr,"value","p:prompt"),N(dim,"value","p:maxSide")]
    if code=="rh-ltx23-avatar":params["fps"]=FPS;nodes.append(N(1586,"value","p:fps"))
    register(code,"video_generate",app,params,[S("image"),S("audio","audio")],["video"],nodes)
register("rh-infinitetalk-avatar","video_generate","2006270540499128322",
    {"prompt":string(2000,"人物面向镜头自然说话"),"maxSide":number(256,1536,960,True),"shake":number(0,1,0),"zoom":number(.5,2,1)},
    [S("image"),S("audio","audio")],["video"],[N(284,"image","a:image"),N(312,"value","p:maxSide"),N(125,"audio","a:audio:0:relative"),N(314,"prompt","p:prompt"),N(369,"value","p:shake"),N(370,"value","p:zoom")])
register("rh-walking-avatar","video_generate","1974323991143952385",
    {"prompt":string(2000,"人物自然行走并面向镜头说话"),"width":DIM(720),"height":DIM(1280)},
    [S("bgImage"),S("personImage"),S("audio","audio")],["video"],
    [N(195,"image","a:bgImage:0:file"),N(137,"image","a:personImage:0:file"),N(171,"audio","a:audio:0:relative"),N(196,"value","p:prompt"),N(198,"value","p:width"),N(199,"value","p:height")])
register("rh-product-avatar","video_generate","2089225455797882881",
    {"prompt":string(8000),"seconds":number(1,30,8,True),"aspectRatio":string(5,"9:16",RATIOS)},
    [S("bgImage"),S("productImage"),S("personImage")],["video"],
    [N(137,"image","a:personImage"),N(148,"image","a:productImage"),N(155,"image","a:bgImage"),N(160,"text","p:prompt"),N(132,"value","p:seconds"),N(195,"aspect_ratio","x:ratio_label"),N(195,"megapixels","c:0.2")],
    notes=["Reference audio is not supported by the source workflow; audio assets are rejected."])
register("rh-image-variation","image_edit","1993979283209125890",
    {"longEdge":number(256,2048,1024,True),"denoise":number(0,1,.5),"count":number(1,8,1,True)},[S("image")],["image"],
    [N(14,"image","a:image"),N(19,"value","p:longEdge"),N(22,"value","p:denoise"),N(23,"value","p:count")],notes=["Source contains a node configuration warning; verify app schema before tenant activation."])
register("rh-product-copy","media_analyze","2048715945006338050",
    {"language":string(50,"中文"),"priceRange":string(100,"0-59元"),"mode":string(50,"标准10屏"),"activity":string(200,"日常销售"),"custom":string(4000,"",minimum=0)},
    [S("image")],["text","image"],[N(118,"image","a:image"),N(83,"value","p:language"),N(89,"value","p:priceRange"),N(88,"value","p:mode"),N(102,"value","p:activity"),N(129,"value","p:custom")])
register("rh-lipsync","video_transform","2044675464228245506",
    {"seconds":number(1,100,10,True),"width":DIM(512),"height":DIM(960),"frames":number(1,60,30,True),"desc":string(2000,"人物在说话")},
    [S("video","video"),S("audio","audio")],["video"],
    [N(228,"video","a:video:0:relative"),N(125,"audio","a:audio:0:relative"),N(343,"value","p:frames"),N(345,"value","p:width"),N(344,"value","p:height"),N(342,"text","x:duration_text"),N(347,"text","p:desc")])
register("rh-dance","video_transform","2033192990398746626",
    {"expression":number(0,2,.9),"chest":number(0,2,.2),"pose":number(0,2,1),"seconds":number(1,60,30,True),"fps":number(1,60,30,True),"mode":string(1,"1",["1"]),"width":DIM(720),"height":DIM(1280)},
    [S("image"),S("video","video")],["video"],
    [N(299,"image","a:image"),N(275,"video","a:video:0:relative"),N(265,"value","p:expression"),N(266,"value","p:chest"),N(297,"value","p:pose"),N(300,"value","x:frames"),N(271,"value","c:false"),N(264,"value","p:fps"),N(293,"select","p:mode"),N(316,"value","p:width"),N(317,"value","p:height")])
register("rh-action-transfer","video_transform","2064930975540404225",
    {"noQualityLoss":{"type":"boolean","default":True},"replacePerson":{"type":"boolean","default":False},"fps":number(1,60,24,True),"maxFrames":number(1,1800,840,True),"customAspect":{"type":"boolean","default":False},"arW":number(1,32,9,True),"arH":number(1,32,16,True)},
    [S("image"),S("video","video")],["video"],
    [N(645,"value","p:noQualityLoss"),N(217,"value","p:replacePerson"),N(603,"value","p:fps"),N(218,"value","p:maxFrames"),N(592,"value","p:customAspect"),N(593,"value","p:arW"),N(594,"value","p:arH"),N(214,"video","a:video:0:relative"),N(157,"image","a:image")])
register("rh-clay-image","image_edit","2075490310729330689",
    {"prompt":string(2000),"aspectRatio":string(5,"9:16",RATIOS),"feature":string(1,"1",["1"])},[S("images",maximum=4)],["image"],
    [N(n,"image",f"a:images:{i}:url:None") for i,n in enumerate([2,9,10,11])]+[N(1,"select","p:feature"),N(3,"text","p:prompt"),N(15,"aspectRatio","p:aspectRatio")])
register("rh-image-upscale","image_edit","2051722999090434050",{"pixelIndex":string(1,"2",["2"])},[S("image")],["image"],[N(36,"image","a:image"),N(82,"index","p:pixelIndex")])
register("rh-video-analyze","media_analyze","2008431161919410178",{"mode":string(1,"3",["1","2","3","4"])},[S("video","video")],["text","image","video"],[N(43,"file","a:video:0:relative"),N(54,"value","p:mode")])
register("rh-video-upscale","video_transform","1990029249488801793",{"minSide":number(256,2160,1088,True)},[S("video","video")],["video"],[N(16,"video","a:video:0:relative"),N(71,"value","p:minSide")])
register("rh-multiref-video","video_generate","2084224746308325377",
    {"prompt":string(8000),"aspectRatio":string(5,"9:16",RATIOS),"duration":number(1,30,8,True),"megapixels":number(.1,2,.6)},[S("imageUrls",minimum=0,maximum=9)],["video"],
    [N(138,"value","p:prompt"),N(132,"value","p:duration"),N(115,"aspect_ratio","x:ratio_label"),N(115,"megapixels","p:megapixels")]+[N(n,"image",f"a:imageUrls:{i}:url:None") for i,n in enumerate([137,139,142,147,149,150,151,152,153])])
register("rh-multimodal-video","video_generate","/openapi/v2/run/workflow/2092878871120142337",
    {"prompt":string(8000),"aspectRatio":RATIO,"duration":number(1,30,10,True),"megapixels":number(.1,2,.5),"extraFactor":number(1,2,1.5)},
    [S("imageUrls",minimum=0,maximum=6),S("audioUrls","audio",0,3),S("videoUrl","video",0)],["video"],
    [N(252,"aspect_ratio","x:ratio_label"),N(252,"megapixels","p:megapixels"),N(259,"value","p:duration"),N(283,"value","p:extraFactor"),N(263,"text","p:prompt")]+
    [N(n,"image",f"a:imageUrls:{i}:url:None") for i,n in enumerate([51,49,50,43,19,23])]+
    [N(n,"audio",f"a:audioUrls:{i}:relative:None") for i,n in enumerate([48,14,15])]+[N(27,"video","a:videoUrl:0:relative:None")])
register("rh-image-face-swap","image_edit","2051131349280538626",
    {"prompt":string(8000),"aspectRatio":string(5,"4:3",RATIOS),"resolution":string(2,"2k",["2k"])},[S("image1"),S("image2")],["image"],
    [N(3,"image","a:image1:0:file"),N(4,"image","a:image2:0:file"),N(2,"text","p:prompt"),N(1,"aspectRatio","p:aspectRatio"),N(1,"resolution","p:resolution")])


# Deliberate product limits, checked against decoded media before paid dispatch.
for code in ("rh-ltx23-avatar","rh-ltx-avatar","rh-infinitetalk-avatar","rh-walking-avatar"):
    for spec in MODELS[code]["asset_slots"]:
        if spec["kind"]=="audio":spec["max_duration_seconds"]=100
    MODELS[code]["notes"].append("Product safety limit: reference audio <=100 seconds; not a provider duration guarantee.")


# Speech controls describe the exact integration, not general model marketing.
# Workflow public schemas inspected at runninghub.cn/ai-detail/<app-id> on 2026-10-12.
for code,label in (("rh-minimax-speech","MiniMax 配音"),("rh-indextts2","IndexTTS2 配音"),("rh-indextts25","IndexTTS 2.5"),
                   ("rh-dialect-speech","四川话配音"),("rh-multidialect-speech","方言配音（自动）")):
    model=MODELS[code]
    model["display_name"]=label
    model["parameter_schema"]["properties"]["speed"]=number(.5,2,1)
    model["speech_controls"]={
        "text":{"parameter":"text","maxLength":model["parameter_schema"]["properties"]["text"]["maxLength"]},
        "voiceReference":{"slot":"audio","required":True},
        "speed":{"supported":True,"parameter":"speed","method":"postprocess","minimum":.5,"maximum":2,"default":1,"step":.05},
        "pitch":{"supported":False},"emotion":{"supported":False}}
    model["notes"].append("Speed uses Core FFmpeg atempo after generation; provider billing remains based on the original generation.")
MODELS["rh-indextts2"]["speech_controls"]["emotionAudio"]={"supported":True,"slot":"emotionAudio","required":False,"method":"native"}
MODELS["rh-dialect-speech"]["speech_controls"]["dialect"]={"supported":True,"parameter":"dialect","method":"native","options":[{"value":"sichuan","label":"四川话"}],"default":"sichuan"}
for key in ("accuracy","model","need_noise_reduction","need_volume_normalization","language_boost"):
    MODELS["rh-minimax-speech"]["speech_controls"][key]={"supported":True,"parameter":key,"method":"native"}


# Official stable channel remains separate from the migrated low-price channel.
register("rh-gpt-image-2-official-edit","image_edit","/openapi/v2/rhart-image-g-2-official/image-to-image",
         {"prompt":string(20000),"aspectRatio":string(5,"9:16",["9:16","16:9","1:1"]),
          "resolution":string(2,"2k",["2k"]),"quality":string(6,"medium",["medium"])},
         [S("imageUrls",maximum=10)],["image"])
MODELS["rh-gpt-image-2-official-edit"]["display_name"]="GPT Image 2 · 官方稳定图生图"

# Native multi-reference talking-head editor. Raw provider prices are not a retail quote.
register("rh-qwen-image-3-pro-edit","image_edit","/openapi/v2/alibaba/qwen-image-3.0-pro/image-edit",
         {"prompt":string(20000),"aspectRatio":string(5,"16:9",["16:9","9:16"])},
         [{**S("imageUrls",maximum=3),"max_size":10*1024*1024}],["image"],
         notes=["Qwen Image 3.0 Pro; JPG/PNG references, maximum three images; native request uses 2K portrait or landscape size.",
                "Price preview underestimates observed image-edit task costs; Admin must configure a scoped total-cost estimate."])
MODELS["rh-qwen-image-3-pro-edit"]["display_name"]="Qwen Image 3.0 Pro · 口播形象"

# These model APIs reject CN submissions with provider error 40310.
# The selected origin is frozen into vendor state before paid dispatch.
for code in ("rh-gpt-image-2","rh-gpt-image-2-edit","rh-gpt-image-2-official-edit"):
    MODELS[code]["api_origin"]="https://www.runninghub.ai"
    MODELS[code]["notes"].append("需要支持该模型的RunningHub全球站共享API Key；账户查询成功不代表模型调用权限可用。")

# Standard reference-generation APIs. Provider documentation and its public
# registry were inspected 2026-10-14; no tenant is enabled by registration.
VIDEO_RATIOS = ["adaptive", *RATIOS]
for family, modes in (("seedance2", ("t2v", "i2v", "multimodal")),
                      ("minimax-h3", ("t2v", "multimodal"))):
    seedance = family == "seedance2"
    for mode in modes:
        suffix = {"t2v": "text-to-video", "i2v": "image-to-video",
                  "multimodal": "multimodal-video" if seedance else "multimodal-to-video"}[mode]
        prefix = "/openapi/v2/rhart-video/sparkvideo-2.0/" if seedance else "/openapi/v2/minimax/hailuo-h3/"
        code = "rh-" + family + "-" + mode
        params = {"prompt": string(20480),
                  "resolution": string(5, "720p" if seedance else "2K", ["480p", "720p"] if seedance else ["2K"]),
                  "duration": string(2, "5", [str(i) for i in range(4 if seedance else 5, 16)]),
                  "ratio": string(8, "adaptive", VIDEO_RATIOS)}
        if seedance:
            params.update(generateAudio={"type": "boolean", "default": True},
                          returnLastFrame={"type": "boolean", "default": False})
            if mode == "t2v": params["webSearch"] = {"type": "boolean", "default": False}
        assets = []
        if mode == "i2v": assets = [S("firstFrameUrl"), S("lastFrameUrl", minimum=0)]
        if mode == "multimodal":
            assets = [S("imageUrls", minimum=0, maximum=9), S("videoUrls", "video", 0, 3), S("audioUrls", "audio", 0, 3)]
            for spec in assets:
                if spec["kind"] in ("video", "audio"):
                    spec.update(min_duration_seconds=2, max_duration_seconds=15)
                    if seedance: spec["max_total_duration_seconds"] = 15
                if not seedance and spec["kind"] == "audio": spec["max_size"] = 15_000_000 - 1
                if spec["kind"] == "video": spec["allowed_mime_types"] = ["video/mp4"]
        register(code, "video_generate", prefix + suffix, params, assets, ["video", "image"] if seedance else ["video"],
                 notes=["Official RunningHub standard API; real provider generation and account entitlement remain unverified.",
                        "Input limits remain at the product's stricter 20 MiB images / 30 MB video cap."])
        MODELS[code]["display_name"] = ("Seedance 2.0" if seedance else "MiniMax H3") + " · " + {"t2v": "文生视频", "i2v": "图生视频", "multimodal": "多参考视频"}[mode]
        MODELS[code]["source_validation_status"] = "provider_documented"
        if mode == "multimodal":
            MODELS[code]["parameter_schema"]["x-asset-constraints"] = {"min_total": 1, "visual_required_for_audio": seedance}


from .rh_video_edit_models import register_video_edit_models
register_video_edit_models(register, string, slot, MODELS)


from .rh_replica_models import register_replica_models
register_replica_models(register, string, number, slot, MODELS)


def public_models():
    return [{k:deepcopy(v) for k,v in model.items() if k not in ("endpoint","nodes","api_origin")} for model in MODELS.values()]
