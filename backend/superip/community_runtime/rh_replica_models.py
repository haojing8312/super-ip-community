"""Opt-in replica workflow contracts from the 2.0.11 reference input schema.

Model names identify the saved application, never an asserted checkpoint.
All node inputs are explicit; empty optional slots never inherit demo media.
"""


def register_replica_models(register, string, number, slot, models):
    ratios = ["1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9", "21:9"]
    n = lambda node, field, source: (str(node), field, source)
    def video(name="video", seconds=10):
        value = slot(name, "video")
        value.update(min_duration_seconds=1, max_duration_seconds=seconds, allowed_mime_types=["video/mp4"])
        return value
    def add(code, app, params, assets, nodes, title, operation="video_transform"):
        register(code, operation, app, params, assets, ["video"], nodes,
                 notes=["2.0.11 source input contract, 2026-10-21. Actual provider quality and account availability require separate verification."])
        models[code]["display_name"] = title
        models[code]["parameter_schema"]["properties"]["instanceType"]["default"] = "ultra"
        models[code]["contract_revision"] = "replica-input-v1-20261021"
    add("rh-ecommerce-replica", "2002046269872828417",
        {"subject": string(100, "人物"), "seconds": number(1, 60, 5, True),
         "fps": {**number(16, 30, 30, True), "enum": [16, 24, 25, 30]},
         "width": {**number(256, 2048, 576, True), "multipleOf": 8},
         "height": {**number(256, 2048, 1024, True), "multipleOf": 8}, "shake": number(0, 1, .2)},
        [slot("image", "image"), video(seconds=60)],
        [n(57,"image","a:image:0:file"), n(255,"video","a:video:0:file"), n(278,"value","p:fps"),
         n(376,"int","p:seconds"), n(259,"value","p:width"), n(260,"value","p:height"),
         n(533,"text","p:subject"), n(375,"value","p:shake")], "商品动作复刻")
    add("rh-background-replace", "2087788235723464706",
        {"prompt":string(2000), "seconds":number(1,10,5,True), "aspectRatio":string(5,"9:16",ratios),
         "megapixels":{**number(.4,1.5,.6),"enum":[.4,.6,1,1.5]}}, [video()],
        [n(184,"video","a:video:0:file"),n(115,"aspect_ratio","x:ratio_label"),
         n(115,"megapixels","p:megapixels"),n(132,"value","p:seconds"),n(138,"value","p:prompt")], "视频换背景")
    add("rh-person-replace-workflow", "2028374986792116225",
        {"prompt":string(2000),"personText":string(50,"人"),"seconds":number(1,10,3,True),
         "fps":number(1,120,30,True),"maxSide":{**number(720,2048,1280,True),"enum":[720,912,1280,1536,2048]}},
        [video(),slot("personImage","image")],
        [n(172,"video","a:video:0:file"),n(149,"image","a:personImage:0:file"),n(135,"value","p:fps"),
         n(154,"value","p:seconds"),n(145,"value","p:maxSide"),n(192,"text","p:prompt"),n(170,"text","p:personText")], "视频人物替换")
    add("rh-bernini-video-edit", "2062398935922204673",
        {"prompt":string(2000),"seconds":number(1,10,5,True),
         "longEdge":{**number(512,1024,912,True),"enum":[512,720,912,1024]},
         "fps":{**number(16,30,25,True),"enum":[16,24,25,30]}}, [video()],
        [n(268,"video","a:video:0:file"),n(330,"value","p:longEdge"),n(331,"value","p:seconds"),
         n(333,"value","p:fps"),n(335,"text","p:prompt")], "视频画面编辑")
    videos = slot("videoUrls","video",0,3)
    videos.update(min_duration_seconds=1,max_duration_seconds=60,allowed_mime_types=["video/mp4"])
    add("rh-shortdrama-reference", "2101728074420281345",
        {"prompt":string(12000),"duration":number(1,60,10,True),"aspectRatio":string(5,"16:9",ratios),
         "megapixels":number(.1,2,.5)},
        [slot("imageUrls","image",0,9),videos,slot("audioUrls","audio",0,3)],
        [n(node,"video",f"a:videoUrls:{i}:file:None") for i,node in enumerate([161,162,163])]+
        [n(node,"audio",f"a:audioUrls:{i}:file:None") for i,node in enumerate([97,159,160])]+
        [n(node,"image",f"a:imageUrls:{i}:file:None") for i,node in enumerate([6,35,36,37,86,87,88,89,90])]+
        [n(29,"aspect_ratio","x:ratio_label"),n(29,"megapixels","p:megapixels"),
         n(27,"value","p:duration"),n(49,"value","p:prompt")], "多素材参考重制", "video_generate")
    for code in ("rh-ecommerce-replica","rh-background-replace","rh-person-replace-workflow","rh-bernini-video-edit","rh-shortdrama-reference"):
        for key, rule in models[code]["parameter_schema"]["properties"].items():
            rule["title"] = {"prompt":"画面要求","seconds":"时长（秒）","duration":"时长（秒）",
                "fps":"帧率","width":"宽度","height":"高度","shake":"抖动强度","subject":"替换主体",
                "aspectRatio":"画面比例","megapixels":"画质","maxSide":"最长边","longEdge":"最长边",
                "personText":"人物识别","instanceType":"运行规格"}.get(key,key)
