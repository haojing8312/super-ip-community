"""Personal media accounts. Each submit callback is called at most once per persisted job."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import uuid
from urllib.parse import urljoin, urlsplit


from .mixtoken_catalog import SIZES, UPSTREAM
from .rh_contract import build_payload
from .speech_contract import normalize
from .storage import Notice

RH = "https://www.runninghub.cn"
BEAR = "https://api.aihotbear.com/"
VOLC = "https://openspeech.bytedance.com"
HOSTS = {
    "runninghub": {
        "rh-images.xiaoyaoyou.com",
        "rh-comfyui01.tos-cn-beijing.volces.com",
        "rh-images-1252422369.cos.ap-beijing.myqcloud.com",
        "rh-images-1252422369.cos.ap-guangzhou.myqcloud.com",
        "rh-images-switch-1252422369.cos.ap-guangzhou.myqcloud.com",
    },
    "aihotbear": {"api.aihotbear.com"},
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def probe(path):
    from PIL import Image

    try:
        with Image.open(path) as im:
            typ = im.get_format_mimetype()
            im.verify()
            return "image", typ, 0
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-of",
                "json",
                "-show_entries",
                "stream=codec_type:format=duration,format_name",
                str(path),
            ],
            capture_output=True,
            check=True,
            timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        raw = json.loads(out.stdout)
        streams = {x["codec_type"] for x in raw["streams"]}
        fmt = raw["format"]["format_name"].split(",")[0]
        seconds = float(raw["format"]["duration"])
        if not 0 < seconds < 86400:
            raise ValueError()
        if "video" in streams and fmt in ("mov", "matroska", "avi"):
            return "video", {"mov": "video/mp4", "matroska": "video/webm", "avi": "video/avi"}[fmt], seconds
        if "audio" in streams:
            return (
                "audio",
                {
                    "mp3": "audio/mpeg",
                    "wav": "audio/wav",
                    "flac": "audio/flac",
                    "ogg": "audio/ogg",
                    "mov": "audio/mp4",
                    "aac": "audio/aac",
                    "opus": "audio/ogg",
                }[fmt],
                seconds,
            )
    except (ValueError, KeyError, subprocess.SubprocessError, OSError):
        pass
    raise Notice("无法验证媒体，请检查文件格式和 FFprobe。")


class Provider:
    def __init__(self, net, identify, secret):
        self.net = net
        self.asset = identify
        self.secret = secret

    def request(self, method, url, **kwargs):
        r = self.net.request(method, url, follow_redirects=False, **kwargs)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data

    def upload(self, identifier):
        asset = self.asset(identifier)
        path = Path(asset["path"])
        with path.open("rb") as stream:
            body = self.request(
                "POST",
                RH + "/openapi/v2/media/upload/binary",
                files={
                    "file": (
                        "input" + (mimetypes.guess_extension(asset["mime"]) or path.suffix),
                        stream,
                        asset["mime"],
                    )
                },
                headers={"Authorization": "Bearer " + self.secret("runninghub")},
            )
        result = body["data"]
        if (
            urlsplit(result["download_url"]).scheme != "https"
            or not result.get("fileName", result.get("filename"))
            or int(result["size"]) != asset["size"]
        ):
            raise Notice("临时素材未上传完整。")
        return {
            "download_url": result["download_url"],
            "fileName": result.get("fileName", result.get("filename")),
        }

    def submit(self, spec, task, begin):
        name = spec["service"]
        key = self.secret(name)
        op = spec["operation"]
        args = spec["inputs"]
        if name == "runninghub":
            if op == "photo_avatar":
                image = self.upload(args["imageAssetId"])
                voice = self.upload(args["audioAssetId"])
                nodes = [
                    ("284", "image", image["download_url"]),
                    ("312", "value", "1024"),
                    ("125", "audio", voice["fileName"]),
                    ("314", "prompt", "人物面向镜头自然说话，身体保持稳定，口型跟随语音，固定机位"),
                    ("369", "value", "0"),
                    ("370", "value", "1"),
                ]
                endpoint = "/openapi/v2/run/ai-app/2006270540499128322"
                payload = {
                    "nodeInfoList": [dict(nodeId=i, fieldName=k, fieldValue=v) for i, k, v in nodes],
                    "instanceType": "ultra" if args.get("mode") == "ultra" else "plus",
                    "usePersonalQueue": False,
                }
            else:
                uploaded = {}
                for file in args["assets"]:
                    uploaded.setdefault(file["slot"], []).append(self.upload(file["assetId"]))
                endpoint, payload = build_payload(
                    args["modelCode"], spec["validated"], uploaded, private_voice_id=task
                )
            if not endpoint.startswith("/openapi/"):
                raise Notice("此模型未配置直连地址。")
            begin()
            obj = self.request(
                "POST", RH + endpoint, headers={"Authorization": "Bearer " + key}, json=payload
            )
            return {"handle": obj["taskId"]}
        if name == "aihotbear":
            if op == "voice_clone":
                f = Path(self.asset(args["sampleAssetId"])["path"])
                with f.open("rb") as stream:
                    begin()
                    body = self.request(
                        "POST",
                        BEAR + "api_audio.php",
                        data={"action": "voice_clone", "api_key": key, "voice_name": args["name"]},
                        files={"audio_file": ("sample" + f.suffix, stream, mimetypes.guess_type(f.name)[0])},
                    )
                if body.get("success") is not True or not body.get("model_id"):
                    raise ValueError()
                return {"voiceId": str(body["model_id"])}
            if op == "lip_sync":
                sources = {
                    "source_video_url": self.upload(args["videoAssetId"])["download_url"],
                    "source_audio_url": self.upload(args["audioAssetId"])["download_url"],
                }
                begin()
                data = self.request(
                    "POST", BEAR + "api/apiKF_submit_task.php", headers={"X-API-KEY": key}, json=sources
                )
                return {"handle": data["task_number"]}
            begin()
            data = self.request(
                "POST",
                BEAR + "api_audio.php",
                data={
                    "action": "tts_generate",
                    "api_key": key,
                    "model_id": args["voiceId"],
                    "text": args["text"],
                },
            )
            if data.get("success") is not True or not data.get("audio_url"):
                raise ValueError()
            return {"links": [urljoin(BEAR, data["audio_url"])]}
        if name == "mixtoken":
            size = SIZES[spec["validated"]["parameters"]["aspectRatio"]]
            parts = []
            for i, ref in enumerate(args["assets"]):
                a = self.asset(ref["assetId"])
                parts.append(
                    (
                        "image[]",
                        (f"ref-{i}" + Path(a["path"]).suffix, Path(a["path"]).read_bytes(), a["mime"]),
                    )
                )
            data = {
                "model": UPSTREAM,
                "prompt": args["parameters"]["prompt"],
                "size": size,
                "quality": "high",
                "input_fidelity": "high",
                "n": "1",
                "output_format": "png",
                "user": task,
            }
            begin()
            obj = self.request(
                "POST",
                "https://api.mixtoken.ai/v1/images/edits",
                data=data,
                files=parts,
                headers={
                    "Authorization": "Bearer " + key,
                    "X-Client-Request-Id": task,
                    "Idempotency-Key": task,
                },
            )
            part = obj["data"][0]
            if part.get("b64_json"):
                return {"bytes": part["b64_json"]}
            return {"links": [part["url"]]}
        if name != "volcengine":
            raise ValueError()
        audio = self.asset(args["audioAssetId"])
        if op == "speech_transcribe":
            encoded = base64.b64encode(Path(audio["path"]).read_bytes()).decode()
            begin()
            res = self.net.post(
                VOLC + "/api/v3/auc/bigmodel/recognize/flash",
                headers={
                    "X-Api-Key": key,
                    "X-Api-Resource-Id": "volc.bigasr.auc_turbo",
                    "X-Api-Request-Id": str(uuid.uuid4()),
                    "X-Api-Sequence": "-1",
                },
                json={
                    "user": {"uid": "community"},
                    "audio": {"data": encoded},
                    "request": {
                        "model_name": "bigmodel",
                        "show_utterances": True,
                        "enable_itn": False,
                        "enable_punc": True,
                    },
                },
            )
            if res.status_code != 200 or res.headers.get("X-Api-Status-Code") != "20000000":
                raise ValueError()
            return {"speech": normalize(res.json(), audio["durationSeconds"], audio["sha256"])}
        headers = {"X-Api-Key": key, "X-Api-Resource-Id": "ata.async.default"}
        text = args["text"]
        params = {"caption_type": "speech", "sta_punc_mode": 3}
        if spec.get("relay"):
            data = {"json": {"audio_text": text, "url": self.upload(args["audioAssetId"])["download_url"]}}
        else:
            params["audio_text"] = text
            headers["Content-Type"] = audio["mime"]
            data = {"content": Path(audio["path"]).read_bytes()}
        begin()
        result = self.request("POST", VOLC + "/api/v1/vc/ata/submit", params=params, headers=headers, **data)
        return {"handle": result["id"]}

    def poll(self, spec, handle):
        name = spec["service"]
        key = self.secret(name)
        if name == "runninghub":
            obj = self.request(
                "POST",
                RH + "/openapi/v2/query",
                headers={"Authorization": "Bearer " + key},
                json={"taskId": handle},
            )
            if obj.get("taskId") != handle:
                raise ValueError()
            if obj.get("status") == "FAILED":
                return {"failed": True}
            if obj.get("status") != "SUCCESS":
                return None
            links = [r["url"] for r in obj.get("results", []) if r.get("url")]
            if not links:
                raise ValueError()
            return {"links": links}
        if name == "aihotbear":
            obj = self.request(
                "GET",
                BEAR + "api/apiKF_get_task_status.php",
                headers={"X-API-KEY": key},
                params={"task_number": handle},
            )["task"]
            if str(obj.get("task_number", handle)) != handle:
                raise ValueError()
            if obj.get("status") == "failed":
                return {"failed": True}
            if obj.get("status") != "completed":
                return None
            return {"links": [urljoin(BEAR, obj["result_video_url"])]}
        obj = self.request(
            "GET",
            VOLC + "/api/v1/vc/ata/query",
            headers={"X-Api-Key": key, "X-Api-Resource-Id": "ata.async.default"},
            params={"id": handle, "blocking": 0},
        )
        if str(obj["code"]) == "2000":
            return None
        if str(obj["code"]) != "0":
            return {"failed": True}
        a = self.asset(spec["inputs"]["audioAssetId"])
        return {
            "speech": normalize(obj, a["durationSeconds"], a["sha256"], supplied_text=spec["inputs"]["text"])
        }


def download(net, service, url, target, limit):
    link = urlsplit(url)
    allowed = HOSTS.get(service, {"oss-us.dimenoss.com"} if service == "mixtoken" else set())
    if (
        link.scheme != "https"
        or link.hostname not in allowed
        or link.username is not None
        or link.port not in (443, None)
        or "\\" in url
    ):
        raise Notice("结果地址未通过验证。")
    with net.stream("GET", url, follow_redirects=False, timeout=180) as res, target.open("xb") as f:
        res.raise_for_status()
        for chunk in res.iter_bytes(65536):
            if f.tell() + len(chunk) > limit:
                raise Notice("结果文件超出可处理范围。")
            f.write(chunk)
