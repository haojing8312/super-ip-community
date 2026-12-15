"""Strict model validation and declarative RunningHub payload construction."""
import math
from decimal import Decimal, InvalidOperation
import re
from copy import deepcopy
from urllib.parse import urlsplit
from .generation_catalog import MODELS, OPERATIONS
from .errors import CloudError


def validate_input(operation, model_code, value):
    model = MODELS.get(model_code)
    if not model or model["operation"] != operation: raise CloudError("invalid_generation_input")
    if not isinstance(value,dict) or set(value)-{"parameters","assets"}: raise CloudError("invalid_generation_input")
    parameters, assets = value.get("parameters",{}), value.get("assets",[])
    if not isinstance(parameters,dict) or not isinstance(assets,list) or len(assets)>20: raise CloudError("invalid_generation_input")
    schema=model["parameter_schema"]
    if set(parameters)-set(schema["properties"]) or set(schema["required"])-set(parameters): raise CloudError("invalid_generation_input")
    result={}
    for key, rule in schema["properties"].items():
        val=parameters.get(key,rule.get("default"))
        kind=rule["type"]
        good = ((kind=="string" and isinstance(val,str) and rule["minLength"]<=len(val)<=rule["maxLength"]
                 and (rule["minLength"]==0 or bool(val.strip())))
            or (kind=="boolean" and type(val) is bool)
            or (kind in ("number","integer") and type(val) in (int,float) and (type(val) is int or math.isfinite(val))
                and (kind!="integer" or type(val) is int) and rule["minimum"]<=val<=rule["maximum"]))
        if not good or ("enum" in rule and val not in rule["enum"]): raise CloudError("invalid_generation_input")
        if "multipleOf" in rule:
            try:
                if Decimal(str(val)) % Decimal(str(rule["multipleOf"])): raise CloudError("invalid_generation_input")
            except InvalidOperation: raise CloudError("invalid_generation_input") from None
        result[key]=val
    slots={s["slot"]:s for s in model["asset_slots"]}
    counts={key:0 for key in slots}
    cleaned=[]
    for item in assets:
        if not isinstance(item,dict) or set(item)!={"slot","kind","url","sha256","size"}: raise CloudError("invalid_generation_input")
        if not isinstance(item["slot"],str):raise CloudError("invalid_generation_input")
        spec=slots.get(item["slot"])
        if not spec or item["kind"]!=spec["kind"]: raise CloudError("invalid_generation_input")
        if type(item["size"]) is not int or not 0<item["size"]<=spec["max_size"]: raise CloudError("media_too_large")
        if not isinstance(item["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",item["sha256"]): raise CloudError("invalid_generation_input")
        if not isinstance(item["url"],str) or not 1<=len(item["url"])<=8192: raise CloudError("invalid_source_url")
        counts[item["slot"]]+=1
        cleaned.append(dict(item))
    if any(not spec["min_count"]<=counts[key]<=spec["max_count"] for key,spec in slots.items()): raise CloudError("invalid_generation_input")
    if model_code=="rh-video-swap" and result["personCount"]==2 and counts["role2Image"]!=1: raise CloudError("invalid_generation_input")
    constraints = schema.get("x-asset-constraints", {})
    if len(cleaned) < constraints.get("min_total", 0): raise CloudError("invalid_generation_input")
    if constraints.get("visual_required_for_audio") and counts.get("audioUrls", 0) and not (counts.get("imageUrls", 0) or counts.get("videoUrls", 0)):
        raise CloudError("invalid_generation_input")
    return {"parameters":result,"assets":cleaned}


def uploaded_value(item, mode):
    url=item["download_url"]
    if mode=="url":return url
    if mode=="file":return item["fileName"]
    # Node loaders differ: some require the path after /input/, others basename.
    path=urlsplit(url).path
    relative=path.split("/input/",1)[1] if "/input/" in path else item["fileName"]
    if not relative or any(x in (".","..","") for x in relative.split("/")): raise CloudError("artifact_unavailable")
    return relative.rsplit("/",1)[-1] if mode=="name" else relative


def build_payload(model_code, data, uploaded, *, private_voice_id=None):
    model=MODELS[model_code]
    params=data["parameters"]
    if model["nodes"] is None:
        payload=deepcopy(params)
        if model.get("speech_controls",{}).get("speed",{}).get("method")=="postprocess":payload.pop("speed",None)
        if model_code in ("rh-seedream-v5-i2i","rh-gpt-image-2-edit","rh-gpt-image-2-official-edit"):payload["imageUrls"]=[uploaded_value(x,"url") for x in uploaded["imageUrls"]]
        if model_code=="rh-qwen-image-3-pro-edit":
            payload.pop("aspectRatio",None)
            payload.update(size={"16:9":"2560*1440","9:16":"1440*2560"}[params["aspectRatio"]],
                           imageNum="1",promptExtend=False,enableThinking=True)
            payload["imageUrls"]=[uploaded_value(item,"url") for item in uploaded["imageUrls"]]
        if model_code=="rh-minimax-hailuo23-fast-i2v":payload["imageUrl"]=uploaded_value(uploaded["image"][0],"url")
        if model_code.startswith(("rh-seedance2-", "rh-minimax-h3-")):
            for spec in model["asset_slots"]:
                items = uploaded.get(spec["slot"], [])
                if items:
                    values = [uploaded_value(item, "url") for item in items]
                    payload[spec["slot"]] = values[0] if spec["max_count"] == 1 else values
        if model_code in {'rh-wan27-video-edit','rh-kling-o3-pro-video-edit'}:
            payload['videoUrl']=uploaded_value(uploaded['videoUrl'][0],'url')
            payload['imageUrls']=[uploaded_value(item,'url') for item in uploaded['imageUrls']]
        if model_code=='rh-wan22-character-replace':
            payload['imageUrl']=uploaded_value(uploaded['image'][0],'url')
            payload['videoUrl']=uploaded_value(uploaded['video'][0],'url')
        if model_code=="rh-minimax-speech":
            if not isinstance(private_voice_id,str) or not re.fullmatch(r"SIP[a-f0-9]{32}1",private_voice_id):
                raise CloudError("invalid_generation_input")
            payload["custom_voice_id"]=private_voice_id
            payload["audio"]=uploaded_value(uploaded["audio"][0],"url")
        return model["endpoint"],payload
    dimensions={"21:9":(896,384),"16:9":(832,480),"4:3":(640,480),"1:1":(576,576),"3:4":(480,640),"9:16":(480,832)}
    labels={"21:9":"21:9 (Ultrawide)","16:9":"16:9 (Widescreen)","4:3":"4:3 (Standard)","1:1":"1:1 (Square)","3:4":"3:4 (Portrait Standard)","9:16":"9:16 (Portrait Widescreen)"}
    labels.update({"2:3":"2:3 (Portrait Photo)","3:2":"3:2 (Photo)"})
    nodes=[]
    for node,field,source in model["nodes"]:
        parts=source.split(":")
        if parts[0]=="p":value=params[parts[1]]
        elif parts[0]=="c":value=source[2:]
        elif parts[0]=="a":
            items=uploaded.get(parts[1],[]);index=int(parts[2]) if len(parts)>2 else 0
            if index>=len(items):
                if len(parts)>4:value=parts[4]
                else:continue
            else:value=uploaded_value(items[index],parts[3] if len(parts)>3 else "url")
        elif parts[1]=="emotion_audio":value=uploaded_value((uploaded.get("emotionAudio") or uploaded["audio"])[0],"url")
        elif parts[1]=="ratio_width":value=dimensions[params["aspectRatio"]][0]
        elif parts[1]=="ratio_height":value=dimensions[params["aspectRatio"]][1]
        elif parts[1]=="ratio_label":value=labels[params["aspectRatio"]]
        elif parts[1]=="frames":value=params["seconds"]*params["fps"]
        elif parts[1]=="duration_text":value="0:"+str(params["seconds"])
        elif parts[1]=="role2":value=uploaded_value(uploaded["role2Image" if params["personCount"]==2 else "role1Image"][0],"url")
        else:raise CloudError("invalid_generation_input")
        nodes.append({"nodeId":node,"fieldName":field,"fieldValue":str(value).lower() if isinstance(value,bool) else str(value)})
    return model["endpoint"],{"nodeInfoList":nodes,"instanceType":params["instanceType"],"usePersonalQueue":False}
